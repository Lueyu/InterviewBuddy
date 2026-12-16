"""TDD tests for Sub-project B Task 2:
- Zero built-in static starter packs
- Step 4 `/api/v1/onboarding/starter-pack/generate` dynamically calls LLM grounded in
  `(industry_key, target_role, target_level, focus_domains)` and persists workspace-scoped questions
- Graceful `llm_unconfigured` fallback when no BYOK/shared LLM is active
"""
from __future__ import annotations

import httpx
import pytest
pytestmark = pytest.mark.usefixtures("self_hosted_source_runtime")
from sqlalchemy import delete, select, update

from types import SimpleNamespace

from app.main import app
from app.models import AppSetting, Question, User, Workspace
from app.models.auth import AuthAccount, AuthSession, AuthThrottle
from app.domains.assessment.exams import LiveExamPaperSchema, LiveExamQuestionSchema, LiveRubricPoint
from app.platform.auth.secret_storage import seal_setting



def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
    )


@pytest.mark.asyncio
async def test_starter_pack_gracefully_degrades_when_llm_unconfigured_and_generates_tailored_pack_when_ready(
    db_session, secrets_key, monkeypatch, mock_private_billing
):
    await db_session.rollback()
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthThrottle))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(Workspace).where(Workspace.slug.like("u-%")))
    await db_session.execute(delete(AppSetting).where(AppSetting.key.like("ws:%:llm") | (AppSetting.key == "llm_sharing")))
    await db_session.commit()

    db_session.add(AppSetting(key="llm_sharing", value={"enabled": False, "per_workspace_daily_limit_cny": "5"}))
    await db_session.commit()

    async with _client() as c:
        reg = await c.post(
            "/api/v1/auth/register",
            json={"username": "pm_starter", "password": "SafePassword123"},
        )
        assert reg.status_code == 201
        ws_id = reg.json()["workspace"]["id"]
        ws_slug = reg.json()["workspace"]["slug"]

        # Step 2: select Product/Growth industry + target role + learning directions
        save = await c.patch(
            "/api/v1/onboarding/state",
            headers={"X-Workspace": ws_slug},
            json={
                "action": "save_profile",
                "industry_key": "tech_ai",
                "target_role": "AI 工程师",
                "target_level": "senior_3_5",
                "focus_domains": ["指标体系与 A/B 实验", "商业模式与增长漏斗"],
            },
        )
        assert save.status_code == 200
        state_data = save.json()
        assert len(state_data["industries"]) == 2
        assert len(state_data["seniority_levels"]) == 5

        # Before BYOK is configured -> Step 4 starter-pack/generate degrades gracefully (no 500, 0 static questions)
        unconf = await c.post(
            "/api/v1/onboarding/starter-pack/generate",
            headers={"X-Workspace": ws_slug},
            json={"count": 4},
        )
        assert unconf.status_code == 200
        assert unconf.json()["status"] == "llm_unconfigured"
        assert unconf.json()["generated_count"] == 0

        # Configure workspace BYOK
        db_session.add(
            AppSetting(
                key=f"ws:{ws_id}:llm",
                value=seal_setting(
                    f"ws:{ws_id}:llm",
                    {
                        "provider": "deepseek",
                        "base_url": "https://api.deepseek.com/v1",
                        "model": "deepseek-chat",
                        "api_key": "sk-pm-byok",
                    },
                ),
            )
        )
        await db_session.commit()

        captured_prompts: list[str] = []
        limits = []
        faulty = None

        async def fake_complete_structured(self, messages, schema_cls, **kwargs):
            captured_prompts.append(str(messages))
            limits.append(kwargs["cfg"].get("output_limit"))
            paper = LiveExamPaperSchema(
                questions=[
                    LiveExamQuestionSchema(
                        format="single_choice",
                        title="在评估 B 端 SaaS 新功能的 A/B 实验时，面对企业账号席位数差异巨大的长尾分布，哪种统计处理最稳健？",
                        difficulty=3,
                        options=[
                            "按租户企业级聚类随机分流并结合 CUPED 协变量缩减方差",
                            "直接按单个点击事件独立做普通双样本 t 检验忽略企业聚类",
                            "只挑选最大的 2 家大客户手工对比周环比",
                            "上线 2 小时后一旦 p<0.1 立即全量停实验",
                        ],
                        answer_index=0,
                        rubric_points=[
                            LiveRubricPoint(title="企业级聚类分流与方差缩减", detail="避免同一企业内网络溢出并降低方差", keywords=["聚类分流", "CUPED"])
                        ],
                        reference_answer="B 端 SaaS 应以企业租户为随机化单元防止溢出效应，并用 CUPED 降低样本量敏感度。",
                    ),
                    LiveExamQuestionSchema(
                        format="multi_choice",
                        title="拆解 B 端商业化订阅产品的净收入留存率（NRR）下降原因时，应当纳入哪些核心指标？",
                        difficulty=3,
                        options=[
                            "存量客户增购与席位扩展率（Expansion）",
                            "降级缩减金额占比（Contraction）",
                            "到期流失客户 ARR 占比（Logo/ARR Churn）",
                            "未注册访客的落地页跳出率",
                        ],
                        answer_indices=[0, 1, 2],
                        rubric_points=[
                            LiveRubricPoint(title="NRR 三要素拆解", detail="增购、缩减与流失共同决定 NRR", keywords=["Expansion", "Contraction", "Churn"])
                        ],
                        reference_answer="NRR = (期初 ARR + Expansion - Contraction - Churn) / 期初 ARR。",
                    ),
                    LiveExamQuestionSchema(
                        format="open",
                        title="当免费试用转付费转化率在近两个季度从 14% 下滑至 9% 时，请给出你的漏斗诊断与实验验证路径。",
                        difficulty=4,
                        rubric_points=[
                            LiveRubricPoint(title="分群与激活漏斗定位", detail="区分渠道客群变化与 Aha Moment 激活率变化", keywords=["客群结构", "Aha Moment"]),
                            LiveRubricPoint(title="实验假设与护栏指标", detail="设计定价/引导实验并设置留存护栏", keywords=["实验", "护栏指标"]),
                        ],
                        reference_answer="先拆解获客渠道客群结构偏移与首周核心功能激活率，再针对卡点做受控实验。",
                    ),
                    LiveExamQuestionSchema(
                        format="case_proposal",
                        title="某协同办公 SaaS 计划向 500 人以上中大型企业推出 AI 助手增值包，请撰写商业化定价、打包分层与首季 GTM 验证方案。",
                        difficulty=4,
                        code_snippet="背景数据：当前存量中大客户 320 家，ARPU 8.5 万元/年，AI 功能月均调用成本约 18 元/活跃席位。",
                        rubric_points=[
                            LiveRubricPoint(title="分层定价与毛利测算", detail="覆盖调用成本并区分席位包与用量阶梯", keywords=["分层定价", "毛利", "用量阶梯"]),
                            LiveRubricPoint(title="种子客户共创与成功指标", detail="明确 PoC 转化率、席位渗透率与续费护栏", keywords=["PoC", "渗透率", "续费"]),
                        ],
                        reference_answer="采用基础席位增购 + 超额用量包双层定价确保毛利 >=70%，首季选取 20 家高活客户做 PoC 共创。",
                    ),
                ]
            )
            data = paper.model_dump()
            assert "focus_domain" in str(schema_cls.model_json_schema())
            data["questions"][0]["focus_domain"] = "指标体系与 A/B 实验"
            data["questions"][1]["focus_domain"] = "不存在的方向"
            data["questions"][2]["focus_domain"] = "商业模式与增长漏斗"
            if faulty == "duplicate":
                data["questions"][-1]["title"] = "  " + data["questions"][0]["title"]
            if faulty == "short":
                data["questions"].pop()
            if faulty == "rubric":
                data["questions"][1]["answer_indices"] = [89, 90]
            if faulty == "changed":
                await db_session.execute(update(Workspace).where(Workspace.id == ws_id).values(target_role="检索工程师"))
                await db_session.commit()
            paper = schema_cls.model_validate(data)
            return SimpleNamespace(ok=True, parsed=paper, raw_text="{}", attempts=1, repairs_applied=())

        from app.ai.llm.adapter import AgentAdapter

        monkeypatch.setattr(AgentAdapter, "complete_structured", fake_complete_structured)

        gen = await c.post(
            "/api/v1/onboarding/starter-pack/generate",
            headers={"X-Workspace": ws_slug},
            json={"count": 4},
        )
        assert gen.status_code == 200
        body = gen.json()
        assert body["status"] == "ready"
        assert body["generated_count"] == 4
        formats = {it["format"] for it in body["items"]}
        assert "case_proposal" in formats
        assert any("AI 工程师" in p for p in captured_prompts)

        # Verify all 4 starter questions belong strictly to `ws_id`
        q_rows = (await db_session.scalars(select(Question).where(Question.workspace_id == ws_id))).all()
        assert len(q_rows) == 4
        assert all((q.generation_meta or {}).get("origin") == "starter_llm" for q in q_rows)

        # Calling generate again without `force=True` is idempotent
        gen_cached = await c.post(
            "/api/v1/onboarding/starter-pack/generate",
            headers={"X-Workspace": ws_slug},
            json={"count": 4},
        )
        assert gen_cached.status_code == 200
        assert gen_cached.json()["generated_count"] == 4
        assert len(captured_prompts) == 1
        assert limits == [8192]
        # Incorrect order, missing or unknown domains may never manufacture mastery.
        assert [q.generation_meta.get("focus_domain") for q in sorted(q_rows, key=lambda q: q.id)] == [
            "指标体系与 A/B 实验", "", "商业模式与增长漏斗", "",
        ]
        assert body["items"][1]["skill_name"] == "未归属能力域"
        assert sorted(bool(q.skill_id) for q in q_rows) == [False, False, True, True]
        for faulty in ("short", "duplicate", "rubric", "changed"):
            bad = await c.post(
                "/api/v1/onboarding/starter-pack/generate",
                headers={"X-Workspace": ws_slug},
                json={"count": 4, "force": True},
            )
            assert bad.status_code == (409 if faulty == "changed" else 502)
            assert len((await db_session.scalars(select(Question).where(Question.workspace_id == ws_id))).all()) == 4

    await db_session.execute(delete(Question).where(Question.workspace_id == ws_id))
    await db_session.execute(
        delete(AppSetting).where(AppSetting.key.like("ws:%:llm") | (AppSetting.key == "llm_sharing"))
    )
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthThrottle))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(Workspace).where(Workspace.slug.like("u-%")))
    await db_session.execute(delete(User).where(User.email.like("acct-%@accounts.local.invalid")))
    await db_session.commit()
