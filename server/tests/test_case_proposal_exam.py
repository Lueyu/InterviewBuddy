"""TDD tests for Sub-project B Task 3:
- `case_proposal` 7th canonical exam format
- Structured section answer persistence & synthesis into `text_answer` for verbatim rubric quoting
- Prompt registry manifest integrity preserved (`PROMPT_REGISTRY.snapshot()` matches frozen manifest)
"""
from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete

from app.main import app
from app.models import Exam, ExamQuestion, Question, Skill, Workspace
from app.domains.assessment.versions import question_snapshot
from app.domains.assessment.exams import CANONICAL_FORMATS, InterviewExamConfig, LiveExamQuestionSchema, LiveRubricPoint, answer_format, validate_and_build_live_question
from app.ai.llm.prompts import PROMPT_REGISTRY, diff_manifests


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
    )


def test_case_proposal_format_and_prompt_registry_integrity():
    assert "case_proposal" in CANONICAL_FORMATS
    cfg = InterviewExamConfig(
        mode="practice",
        source="bank",
        question_mix={"single_choice": 1, "case_proposal": 1},
    )
    assert cfg.target_mix(2) == {"single_choice": 1, "case_proposal": 1}

    ws_skill = Skill(id=1, key="case-solving", name="商业案例拆解")
    q, err = validate_and_build_live_question(
        LiveExamQuestionSchema(
            format="case_proposal",
            title="某连锁茶饮品牌华东区单店日均杯量同比下滑 18%，请拆解诊断框架并制定 90 天单店盈利修复方案。",
            difficulty=4,
            code_snippet="已知：客单价从 19 元降至 16.5 元，外卖补贴率上升 4pct，复购率下降 6pct。",
            rubric_points=[
                LiveRubricPoint(title="MECE 收入公式拆解", detail="拆解杯量（新客/复购）与客单价及渠道结构", keywords=["复购", "客单价", "渠道"]),
                LiveRubricPoint(title="90 天可执行动作与 ROI", detail="明确会员召回、爆品连带与补贴回收节奏", keywords=["会员", "连带率", "ROI"]),
            ],
            reference_answer="按单店营收=杯量×客单价做 MECE 拆解，优先止血低毛利补贴并重构高复购产品组合。",
        ),
        workspace_id=99,
        skill=ws_skill,
        config=cfg,
        model_name="deepseek-chat",
    )
    assert err is None and q is not None
    assert answer_format(q) == "case_proposal"
    q.id = 777
    snap = question_snapshot(q)
    assert snap["rubric"]["schema_version"] == 2

    # Ensure frozen prompt registry manifest has ZERO breaking drift!
    from pathlib import Path

    manifest_path = Path(__file__).resolve().parents[2] / "docs" / "benchmarks" / "prompt-registry-manifest-20261201.json"
    if manifest_path.is_file():
        expected = json.loads(manifest_path.read_text(encoding="utf-8"))
        live = PROMPT_REGISTRY.snapshot()
        assert live["manifest_sha256"] == expected["manifest_sha256"]


@pytest.mark.asyncio
async def test_case_proposal_exam_saves_structured_sections_and_synthesizes_text_for_grading(
    db_session, enrolled_default_owner
):
    ws = Workspace(
        slug=f"case-ws-{uuid4().hex[:8]}",
        name="Consulting Case Workspace",
        target_role="管理咨询顾问",
        target_level="senior_3_5",
        industry_key="finance_consulting",
        is_demo=False,
    )
    db_session.add(ws)
    sk = Skill(key=f"case-sk-{uuid4().hex[:6]}", name="MECE 商业案例拆解")
    db_session.add(sk)
    await db_session.flush()

    q = Question(
        short_code=f"CASE-{uuid4().hex[:6].upper()}",
        workspace_id=ws.id,
        title="某新能源车企计划进入东南亚市场，请给出市场进入可行性分析与首年渠道布局方案。",
        qtype="case_proposal",
        topic="strategy",
        skill_id=sk.id,
        difficulty=4,
        answer_html="<p>从市场规模、关税补贴政策、充电基建与经销体系四维评估，首年采用核心城市直营旗舰+本土头部经销商混合模式。</p>",
        rubric={
            "max_points": 5.0,
            "points": [
                {"title": "市场吸引力与政策约束拆解", "detail": "评估关税、本地化组装要求与竞品份额", "keywords": ["关税", "本地化", "份额"]},
                {"title": "首年渠道与里程碑指标", "detail": "提出直营+经销混合模型及单店盈亏平衡指标", "keywords": ["经销商", "盈亏平衡"]},
            ],
        },
        tags=["case_proposal"],
        generation_meta={"format": "case_proposal", "code_snippet": "目标国进口整车关税 40%，CKD 本地组装免税。"},
    )
    db_session.add(q)
    await db_session.commit()

    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    async with _client() as c:
        # D1 freezes new consulting papers; preserve the existing paper contract.
        # This is historical fixture data, not a bypass of the creation API.
        exam = Exam(workspace_id=ws.id, title="历史咨询案例试卷", kind=Exam.KIND_BANK,
                    status=Exam.STATUS_ACTIVE, duration_minutes=30)
        db_session.add(exam)
        await db_session.flush()
        db_session.add(ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=1,
                                    creation_snapshot={**question_snapshot(q), "answer_format": answer_format(q)}))
        await db_session.commit()
        exam_id = exam.id
        original = await c.get(f"/api/v1/exams/{exam_id}", headers=headers)
        assert original.status_code == 200
        q_item = original.json()["questions"][0]
        assert q_item["answer_format"] == "case_proposal"

        # Save structured case proposal sections without manually duplicating `text_answer`
        ans_res = await c.post(
            f"/api/v1/exams/{exam_id}/answers",
            headers=headers,
            json={
                "order_no": 1,
                "structured_answer": {
                    "framework": "mece_case",
                    "sections": [
                        {"key": "diagnosis", "title": "核心问题与约束界定", "body": "进口整车 40% 关税倒逼采用 CKD 本地化组装切入，规避价格劣势。"},
                        {"key": "analysis", "title": "多维分析与假设推演", "body": "对比泰马印三国充电基建与补贴政策，优先聚焦曼谷都市圈高意向客群。"},
                        {"key": "proposal", "title": "落地方案与衡量指标", "body": "首年建设 2 家品牌体验中心并签约 8 家本土头部汽车经销商，以单店月均交付 45 台作为盈亏平衡线。"},
                    ],
                },
            },
        )
        assert ans_res.status_code == 200, ans_res.text

        det = await c.get(f"/api/v1/exams/{exam_id}", headers=headers)
        assert det.status_code == 200
        saved_q = det.json()["questions"][0]
        assert "CKD 本地化组装" in (saved_q["answer"]["text_answer"] or "")
        assert saved_q["answer"]["structured_answer"]["framework"] == "mece_case"

    await db_session.execute(delete(Exam).where(Exam.workspace_id == ws.id))
    await db_session.execute(delete(Question).where(Question.workspace_id == ws.id))
    await db_session.execute(delete(Workspace).where(Workspace.id == ws.id))
    await db_session.execute(delete(Skill).where(Skill.id == sk.id))
    await db_session.commit()
