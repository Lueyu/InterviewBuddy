"""Slice A tests: Consulting Curriculum unlock, /case-tutor skill, non-repo runner gating, and Voice Mock blank filter."""
from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete

from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.ai.harness.tools.generic.skill_tool import LoadSkillArgs, load_skill_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.domains.study.builtin_skills import (
    build_skill_directive,
    resolve_skill_alias,
    serialize_skill_catalog,
)
from app.domains.study.curriculum.author_edge import list_available_runners
from app.domains.study.voice.mock_workflow import _select_calibration_questions


@pytest.fixture(autouse=True)
def _ensure_default_packs() -> None:
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.all():
        reg.packs.load_default_packs()


def test_case_tutor_skill_registered_exclusively_in_consulting_pack() -> None:
    reg = get_harness_registry()
    pack = reg.packs.get("management-consulting")
    assert pack is not None
    assert "case-tutor" in pack.pack_skills

    entry = reg.skills.resolve_for_pack("case-tutor", pack_id="management-consulting", pack_registry=reg.packs)
    assert entry is not None
    assert entry.name == "case-tutor"
    assert entry.command == "/case-tutor"
    assert entry.pack_id == "management-consulting"
    assert entry.path.is_file()
    body = entry.path.read_text(encoding="utf-8")
    assert "行业指标卡" in body
    assert "财务三表" in body
    assert "cloud_concept" in body
    assert "html_explorable" in body

    # Tech pack must not expose case-tutor
    ai_entry = reg.skills.resolve_for_pack("case-tutor", pack_id="ai-engineering", pack_registry=reg.packs)
    assert ai_entry is None

    assert resolve_skill_alias("case-tutor", pack_id="management-consulting") == ("case-tutor", {})

    catalog = serialize_skill_catalog(pack_id="management-consulting")
    ct_item = next((item for item in catalog if item["id"] == "case-tutor"), None)
    assert ct_item is not None
    assert ct_item["icon"] == "graduation-cap"
    assert [p["key"] for p in ct_item["params"]] == ["stage", "focus"]

    directive = build_skill_directive(
        "case-tutor",
        {"stage": "html", "focus": "valuation"},
        pack_id="management-consulting",
    )
    assert "精讲模式=生成交互精讲 HTML (html)" in directive
    assert "专题范式=财务三表与估值 (valuation)" in directive


@pytest.mark.asyncio
async def test_load_skill_case_tutor_returns_protocol() -> None:
    ctx = AgentToolContext(
        workspace_id=1,
        session_id=None,
        tool_call_id="tc-load-ct",
        is_owner=True,
        pack_id="management-consulting",
    )
    res = await load_skill_tool(None, ctx, LoadSkillArgs(name="/case-tutor"))
    assert res["ok"] is True
    assert res["name"] == "case-tutor"
    assert res["command"] == "/case-tutor"
    assert "curriculum_author" in res["content"]
    assert "metric_card" in res["content"]


def test_list_available_runners_hides_repo_and_ide_runners_for_consulting() -> None:
    res = list_available_runners(999, allow_repo_scan=False)
    runner_ids = [r["runner_id"] for r in res["runners"]]
    assert runner_ids == ["cloud_concept", "task_pack"]
    assert res["online_wss"] is False
    assert res["managed_repos"] == []
    assert res["authorized_roots"] == []
    assert "source_repo" not in res["create_params_hint"]["optional"]


@pytest.mark.asyncio
async def test_consulting_html_and_markdown_author_engines_use_consulting_prompts() -> None:
    from codekit.curriculum_author_engine import AuthorLlmReply
    from codekit.curriculum_consulting_prompts import (
        CONSULTING_AUTHOR_SYSTEM_PROMPT,
        CONSULTING_HTML_EXPLORABLE_SYSTEM_PROMPT,
        is_consulting_personalization,
    )
    from codekit.curriculum_html_author import author_html_explorable_lesson

    pers = {"pack_id": "management-consulting", "profile": {"industry_key": "management_consulting"}}
    assert is_consulting_personalization(pers) is True
    assert is_consulting_personalization({"pack_id": "ai-engineering"}) is False
    assert "行业指标卡" in CONSULTING_HTML_EXPLORABLE_SYSTEM_PROMPT
    assert "Adjusted EBITDA" in CONSULTING_HTML_EXPLORABLE_SYSTEM_PROMPT
    assert "零软件/代码术语" in CONSULTING_AUTHOR_SYSTEM_PROMPT

    captured_system: list[str] = []

    async def _fake_llm(messages, _max_tokens):
        captured_system.append(str(messages[0]["content"]))
        return AuthorLlmReply(
            ok=True,
            content=json.dumps(
                {
                    "title": "消费零售单店 UE 与坪效指标卡",
                    "brand_mark": "CASE · 指标卡",
                    "kicker": "MANAGEMENT CONSULTING",
                    "lead": "用单店盈利公式拆清坪效与外卖补贴对净利的真实影响。",
                    "hero_metrics": [{"value": "18个月", "label": "单店标准回本周期 [行业参考区间]", "tone": "good"}],
                    "sections": [
                        {
                            "id": "act-1",
                            "nav_label": "01 直觉",
                            "kicker": "ACT 01",
                            "title": "单店盈利目标函数",
                            "body_html": "<p>营收上升但利润下滑，通常来自实收客单价和外卖佣金率双杀。</p><div class='stage'><div class='range-row'><input id='cup-range' type='range' min='5000' max='15000' value='10000'/><span id='cup-out'>10000</span></div></div>",
                        },
                        {
                            "id": "act-2",
                            "nav_label": "02 指标卡",
                            "kicker": "ACT 02",
                            "title": "核心行业指标与口径",
                            "body_html": "<table class='kv-table'><thead><tr><th>指标</th><th>公式</th><th>含义</th></tr></thead><tbody><tr><td>坪效</td><td>月营收/面积</td><td>空间产出效率</td></tr></tbody></table><div class='stage'><button type='button' id='mode-btn' class='ctrl-btn'>切换外卖占比</button><span id='margin-out'>20%</span></div>",
                        },
                        {
                            "id": "act-3",
                            "nav_label": "03 口述",
                            "kicker": "ACT 03",
                            "title": "30 秒高管汇报骨架",
                            "body_html": "<p>结论先行：立即缩减低毛利满减，并设置 90 天单店复购试点。</p>",
                        },
                    ],
                    "source_anchors": ["行业参考：连锁茶饮单店模型口径"],
                    "interactive_script": "(function(){var r=document.getElementById('cup-range'),o=document.getElementById('cup-out'),b=document.getElementById('mode-btn'),m=document.getElementById('margin-out');if(r&&o){r.addEventListener('input',function(){o.textContent=r.value;});}if(b&&m){b.addEventListener('click',function(){m.textContent=m.textContent==='20%'?'15%':'20%';});}})();",
                    "cards": [
                        {
                            "external_card_key": "ue_c1",
                            "question": "营收增长 8% 但单店净利跌 22%，第一轮如何 MECE 排查？",
                            "answer": "先按单店利润=杯量×实收客单价×(1-变动成本率-佣金率)-固定成本拆解，区分堂食与外卖单杯净贡献。",
                            "knowledge_point": "单店盈利公式树",
                            "card_kind": "metric",
                            "requires_dimensions": ["mece_structure", "quantitative_sizing"],
                        },
                        {
                            "external_card_key": "ue_c2",
                            "question": "为何外卖满减容易造成以价换量陷阱？",
                            "answer": "满减同时压低实收客单价并抬高平台佣金占比，固定人工租金不变时净利率非线性下滑。",
                            "knowledge_point": "渠道毛利稀释",
                            "card_kind": "tradeoff",
                            "requires_dimensions": ["quantitative_sizing"],
                        },
                        {
                            "external_card_key": "ue_c3",
                            "question": "如何用 30 秒金字塔结构向 CEO 汇报 90 天止血方案？",
                            "answer": "先亮明建议收缩低毛利满减并重构外卖套餐，随后给 2 条量化毛利测算与 1 条老客流失对冲措施。",
                            "knowledge_point": "高管电梯汇报",
                            "card_kind": "concept",
                            "requires_dimensions": ["synthesis_recommendation"],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            tokens_used=420,
            model="fake-llm",
        )

    res = await author_html_explorable_lesson(
        llm_caller=_fake_llm,
        mode="concept_cloud",
        topic="消费零售单店 UE 与坪效指标卡",
        external_key="retail_ue_card",
        personalization_packet=pers,
    )
    assert res["ok"] is True, res
    assert captured_system and "管理咨询合伙人" in captured_system[0]
    assert "tech-tutor v3" not in captured_system[0]
    # Rendered HTML shell must use consulting anchor label (never "源码与证据锚点")
    assert "参考资料与口径锚点" in res["lesson"]["body_html"]
    assert "源码与证据锚点" not in res["lesson"]["body_html"]

    # Markdown author engine also dispatches consulting prompts (zero code-walkthrough / 源码级精读)
    from codekit.curriculum_author_engine import author_curriculum_lesson
    from codekit.curriculum_html_author import build_html_task_pack_markdown
    from codekit.curriculum_tools import build_task_pack_markdown

    md_prompts: list[str] = []

    async def _capture_md_llm(messages, _max_tokens):
        md_prompts.append("\n".join(str(m.get("content") or "") for m in messages))
        return AuthorLlmReply(ok=False, error="stop_after_outline")

    await author_curriculum_lesson(
        llm_caller=_capture_md_llm,
        mode="concept_cloud",
        topic="Commercial DD 估值排雷",
        external_key="dd_val",
        personalization_packet=pers,
    )
    assert md_prompts
    assert "管理咨询" in md_prompts[0]
    assert "核心链路与源码级精读" not in md_prompts[0]

    # Task pack exports for consulting must not leak tech-tutor v3 / 源码
    html_tp = build_html_task_pack_markdown({"task_id": 1, "topic": "行业指标卡", "personalization_packet": pers})
    md_tp = build_task_pack_markdown({"task_id": 2, "topic": "行业指标卡", "personalization_packet": pers})
    assert "tech-tutor v3" not in html_tp and "源码" not in html_tp
    assert "code_mechanism" not in md_tp and "关注代码" not in md_tp


@pytest.mark.asyncio
async def test_http_consulting_author_runners_and_fail_closed_repo_guard(
    db_session, enrolled_default_owner, monkeypatch
) -> None:
    from app.main import app
    from app.models import CurriculumAuthorTask, Workspace

    ws = Workspace(
        slug=f"mc-cur-{uuid4().hex[:8]}",
        name="Consulting Curriculum WS",
        industry_key="management_consulting",
        pack_id="management-consulting",
        target_role="管理咨询顾问",
        is_demo=False,
    )
    db_session.add(ws)
    await db_session.commit()

    scheduled: list[int] = []
    monkeypatch.setattr(
        "app.domains.study.curriculum.author_service.schedule_cloud_concept_task",
        lambda task_id, _ws_id, existing_lesson=None: scheduled.append(int(task_id)),
    )

    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        r_runners = await client.get("/api/v1/study/curriculum/author-runners", headers=headers)
        assert r_runners.status_code == 200, r_runners.text
        assert [r["runner_id"] for r in r_runners.json()["runners"]] == ["cloud_concept", "task_pack"]

        # Fail-closed when consulting explicitly asks for builtin, mcp_pull, or source_repo
        for bad_payload in (
            {"mode": "create", "content_format": "html_explorable", "topic": "财务估值", "runner_type": "builtin", "runner_id": "builtin", "source_repo": "/tmp/repo"},
            {"mode": "create", "content_format": "html_explorable", "topic": "财务估值", "runner_type": "mcp_pull", "runner_id": "mcp_pull"},
            {"mode": "concept_cloud", "content_format": "html_explorable", "topic": "财务估值", "runner_type": "cli_adapter", "runner_id": "claude"},
        ):
            r_bad = await client.post("/api/v1/study/curriculum/author-tasks", headers=headers, json=bad_payload)
            assert r_bad.status_code == 403, f"Expected 403 for {bad_payload}, got {r_bad.status_code}: {r_bad.text}"
            assert r_bad.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

        # Succeeds cleanly with cloud_concept + html_explorable
        r_ok = await client.post(
            "/api/v1/study/curriculum/author-tasks",
            headers=headers,
            json={
                "mode": "concept_cloud",
                "content_format": "html_explorable",
                "topic": "商业尽调 Adjusted EBITDA 排雷",
                "runner_type": "cloud_concept",
                "runner_id": "cloud_concept",
            },
        )
        assert r_ok.status_code == 201, r_ok.text
        body = r_ok.json()
        assert body["ok"] is True
        assert body["task"]["runner_type"] == "cloud_concept"
        assert body["task"]["content_format"] == "html_explorable"
        assert scheduled

    await db_session.execute(delete(CurriculumAuthorTask).where(CurriculumAuthorTask.workspace_id == ws.id))
    await db_session.execute(delete(Workspace).where(Workspace.id == ws.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_voice_mock_consulting_calibration_excludes_blank_and_choice_questions(db_session) -> None:
    from app.models import Question, Skill, Workspace, WorkspaceSkill

    ws = Workspace(
        slug=f"mc-voice-cal-{uuid4().hex[:8]}",
        name="Consulting Voice Cal",
        industry_key="management_consulting",
        pack_id="management-consulting",
        target_role="管理咨询顾问",
        is_demo=False,
    )
    db_session.add(ws)
    await db_session.commit()

    loaded_pack = get_harness_registry().packs.get_loaded("management-consulting")
    assert loaded_pack is not None

    # Pre-existing DB rows lacking generation_meta.format (e.g. legacy MC-CASE-03) and spaced {{ blank_0 }} must also be skipped
    legacy_spot = Question(
        short_code=f"LEGACY-SPOT-{uuid4().hex[:6]}",
        workspace_id=ws.id,
        title="旧库商业尽调排错题",
        qtype="open",
        topic="commercial_dd",
        difficulty=4,
        rubric={"points": [{"title": "EBITDA", "detail": "EBITDA"}]},
        generation_meta={"exhibit": {"type": "table", "title": "T", "columns": ["A", "B"], "rows": [["1", "2"]]}, "answer_key": {"k": 1}},
        tags=["spot_bug", "consulting_upgrade"],
    )
    spaced_blank = Question(
        short_code=f"SPACED-BLANK-{uuid4().hex[:6]}",
        workspace_id=ws.id,
        title="市场规模约 {{ blank_0 }} 亿元",
        qtype="open",
        topic="sizing",
        difficulty=3,
        rubric={"points": [{"title": "Sizing", "detail": "Sizing"}]},
        generation_meta={"exhibit": {"type": "table", "title": "T", "columns": ["A", "B"], "rows": [["1", "2"]]}, "answer_key": {"k": 1}},
        tags=["sizing"],
    )
    db_session.add_all([legacy_spot, spaced_blank])
    await db_session.flush()

    selected = await _select_calibration_questions(
        db_session,
        ws,
        loaded_pack,
        count=5,
        pack_id="management-consulting",
    )
    assert len(selected) >= 2
    codes = {q.short_code.split("-W")[0] for q in selected}
    assert "MC-CASE-05" not in codes
    assert "MC-CASE-03" not in codes
    assert legacy_spot.short_code not in {q.short_code for q in selected}
    assert spaced_blank.short_code not in {q.short_code for q in selected}
    assert all("{{blank_" not in (q.title or "") and "{{ blank_" not in (q.title or "") for q in selected)
    assert {"MC-CASE-01", "MC-CASE-02"}.issubset(codes)

    await db_session.execute(delete(Question).where(Question.workspace_id == ws.id))
    await db_session.execute(delete(WorkspaceSkill).where(WorkspaceSkill.workspace_id == ws.id))
    await db_session.execute(delete(Workspace).where(Workspace.id == ws.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_case_tutor_accept_prep_seam_and_multi_turn_persistence(db_session) -> None:
    from types import SimpleNamespace
    from app.api.v1.study_chat_accept_prep import _build_reply_coach_and_update_context
    from app.api.v1.study_chat_schemas import NewMessage
    from app.domains.study.chat.tech_tutor_turn import (
        advance_tech_tutor_session_state,
        apply_persisted_tech_tutor_skill,
    )
    from app.models import StudySession, Workspace

    mc_ws = Workspace(
        slug=f"mc-seam-{uuid4().hex[:8]}",
        name="MC Seam WS",
        industry_key="management_consulting",
        pack_id="management-consulting",
        is_demo=False,
    )
    ai_ws = Workspace(
        slug=f"ai-seam-{uuid4().hex[:8]}",
        name="AI Seam WS",
        industry_key="tech_ai",
        pack_id="ai-engineering",
        is_demo=False,
    )
    db_session.add_all([mc_ws, ai_ws])
    await db_session.flush()
    mc_sess = StudySession(workspace_id=mc_ws.id, title="MC Tutor", context={})
    ai_sess = StudySession(workspace_id=ai_ws.id, title="AI Tutor", context={})
    db_session.add_all([mc_sess, ai_sess])
    await db_session.commit()

    body = NewMessage(
        request_id="req-ct-seam-1",
        content="/case-tutor 精讲商业尽调 EBITDA",
        action="explain",
        active_skill="case-tutor",
        active_skills=["case-tutor"],
        skill_params={"stage": "html", "focus": "valuation"},
        skill_params_map={"case-tutor": {"stage": "html", "focus": "valuation"}},
    )
    scrub_clean = SimpleNamespace(redacted=False, detected_kinds=[], suggested_card_kind=None)

    # 1. Real accept_prep seam preserves /case-tutor for management-consulting and rejects it for ai-engineering
    mc_coach = await _build_reply_coach_and_update_context(
        db_session, mc_ws, mc_sess, 1, body,
        mode="free", language="zh-CN", corr_id=None, trace_hdr=None, accept_version=1,
        principal=None, scrub_res=scrub_clean, admission=None, workflow_binding=None, exam_review_binding=None,
    )
    assert mc_coach["active_skills"] == ["case-tutor"]
    assert mc_coach["skill_params_map"]["case-tutor"]["focus"] == "valuation"

    ai_coach = await _build_reply_coach_and_update_context(
        db_session, ai_ws, ai_sess, 2, body,
        mode="free", language="zh-CN", corr_id=None, trace_hdr=None, accept_version=1,
        principal=None, scrub_res=scrub_clean, admission=None, workflow_binding=None, exam_review_binding=None,
    )
    assert "case-tutor" not in (ai_coach.get("active_skills") or [])

    # 2. Multi-turn persistence keeps /case-tutor alive across plain follow-up turn
    st1 = advance_tech_tutor_session_state(
        None,
        explicit_invoked=True,
        active_skill_ids=["case-tutor"],
        coach=mc_coach,
        user_text="/case-tutor 财务估值",
        study_note_id=42,
    )
    assert st1 is not None and st1["active"] is True and st1["skill_id"] == "case-tutor" and st1["focus"] == "valuation"

    follow_coach: dict = {}
    follow_skills, exp = apply_persisted_tech_tutor_skill(
        [], follow_coach, st1, "我觉得一次性补贴应该剔除", pack_id="management-consulting",
    )
    assert exp is False
    assert follow_skills == ["case-tutor"]
    assert follow_coach["skill_params_map"]["case-tutor"]["focus"] == "valuation"

    await db_session.execute(delete(StudySession).where(StudySession.workspace_id.in_([mc_ws.id, ai_ws.id])))
    await db_session.execute(delete(Workspace).where(Workspace.id.in_([mc_ws.id, ai_ws.id])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_curriculum_author_workflow_proposals_normalize_consulting_runners(db_session) -> None:
    from app.domains.study.curriculum.author_workflow import (
        _prepare_create_proposal,
        _prepare_update_proposal,
    )
    from app.domains.study.curriculum.patch_service import _compose_patch_instructions
    from app.models import StudyNote, Workspace

    ws = Workspace(
        slug=f"mc-wf-{uuid4().hex[:8]}",
        name="Consulting WF",
        industry_key="management_consulting",
        pack_id="management-consulting",
        is_demo=False,
    )
    db_session.add(ws)
    await db_session.flush()
    note = StudyNote(workspace_id=ws.id, kind="curriculum", title="单店 UE 指标卡", external_key="ue_card")
    db_session.add(note)
    await db_session.commit()

    ctx = AgentToolContext(workspace_id=ws.id, session_id=1, tool_call_id="tc-mc-wf", is_owner=True, pack_id="management-consulting")

    # Default runner_type="builtin" on consulting create & update proposals must normalize to cloud_concept
    cr = await _prepare_create_proposal(db_session, ctx, {"topic": "消费品指标卡", "content_format": "html_explorable"})
    assert cr["ok"] is True
    assert cr["params"]["runner_type"] == "cloud_concept"
    assert cr["params"]["mode"] == "concept_cloud"

    up = await _prepare_update_proposal(db_session, ctx, {"note_id": note.id, "user_instructions": "补强毛利公式"})
    assert up["ok"] is True
    assert up["params"]["runner_type"] == "cloud_concept"

    # Explicit mcp_pull or source_repo fails closed pre-approval
    bad = await _prepare_create_proposal(db_session, ctx, {"topic": "x", "runner_type": "mcp_pull"})
    assert bad["ok"] is False and bad["error_code"] == "PACK_CAPABILITY_DISABLED"

    # Patch instructions for consulting stay free of tech-tutor v3 / 零源码主视图
    patch_txt = _compose_patch_instructions(
        note_title="单店 UE",
        content_format="html_explorable",
        exam_id=9,
        exam_phase="post",
        exam_score=65.0,
        hake_gain=0.2,
        zero_rubric_holes=1,
        gaps=[{"order_no": 1, "question_title": "盈利下滑", "zero_criteria": ["quantitative_sizing"], "missed_points": [], "critical_errors": []}],
        is_consulting=True,
    )
    assert "case-tutor" in patch_txt and "tech-tutor v3" not in patch_txt and "零源码主视图" not in patch_txt

    await db_session.execute(delete(StudyNote).where(StudyNote.workspace_id == ws.id))
    await db_session.execute(delete(Workspace).where(Workspace.id == ws.id))
    await db_session.commit()
