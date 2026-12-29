"""Tests for live exam normalizer, seamless 3-tier bank backfill, 4-layer diagnostics, and task clear/delete."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import exams, tasks as tasks_api
from app.config import get_settings
from app.main import app
from app.models import (
    BackgroundTask,
    Exam,
    ExamQuestion,
    Question,
    ScoringRun,
    Skill,
    StudySession,
    SystemDiagnostic,
)
from app.domains.assessment import live_tasks as live_exam_tasks
from app.ai.telemetry.diagnostics import redact_sensitive_payload, redact_sensitive_text
from app.domains.assessment.exams import InterviewExamConfig, normalize_live_question_item, validate_and_build_live_question_detailed
from app.ai.llm.adapter import LLMCallResult
from app.ai.llm.adapter import adapter as llm_adapter


def _client(workspace, lang: str = "zh") -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test/api/v1/",
        headers={
            "X-Api-Token": get_settings().api_token,
            "X-Workspace": workspace.slug,
            "Accept-Language": lang,
        },
    )


def _fake_cfg() -> dict[str, str]:
    return {
        "source": "db",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key": "sk-super-secret-live-key-9999999999",
    }


@pytest_asyncio.fixture
async def session_override(db_session, enrolled_default_owner, monkeypatch):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def _dep():
        async with factory() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, exams.get_session, _dep)
    monkeypatch.setitem(app.dependency_overrides, tasks_api.get_session, _dep)
    try:
        yield factory
    finally:
        for tid, task in list(live_exam_tasks._ACTIVE_TASKS.items()):
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except BaseException:
                pass
            live_exam_tasks._ACTIVE_TASKS.pop(tid, None)
        live_exam_tasks._SUBSCRIBERS.clear()


def test_normalizer_repairs_harmless_drift_and_rejects_broken_items():
    cfg = InterviewExamConfig(
        mode="practice",
        source="ai_live",
        topic="RAG 工程",
        question_types=["single_choice", "fill_blank", "open"],
        difficulty=3,
    )
    skill = SimpleNamespace(id=1, key="rag", name="RAG")

    # 1. Single choice with alias keys, letter answer "B", extra explanation key, missing rubric_points
    raw_sc = {
        "type": "single_choice",
        "id": "q-1",
        "question": "混合检索中哪一步最有助于降低噪声并提升 Top-K 精度？",
        "choices": [
            "随机采样 chunk",
            "引入 Cross-Encoder 重排精筛候选文档",
            "仅依赖关键词完全匹配",
            "不做切分整库塞入上下文",
        ],
        "answer": "B",
        "explanation": "Cross-Encoder 具备更细粒度的查询-文档交叉注意力。",
        "difficulty": "3",
    }
    norm_sc, repairs_sc = normalize_live_question_item(raw_sc, expected_formats=["single_choice"])
    assert norm_sc["format"] == "single_choice"
    assert norm_sc["answer_index"] == 1
    assert "id" not in norm_sc and "explanation" not in norm_sc
    assert repairs_sc
    res_sc = validate_and_build_live_question_detailed(
        raw_sc, workspace_id=1, skill=skill, config=cfg, model_name="deepseek-chat"
    )
    assert res_sc.question is not None
    assert res_sc.error_message is None

    # 2. Fill blank with 1-based spaced {{ blank_1 }} / {{ blank_2 }} and string-array blanks
    raw_fb = {
        "format": "fill_blank",
        "title": "在 RAG 流水线中，先通过 {{ blank_1 }} 召回候选，再通过 {{ blank_2 }} 做精排。",
        "blanks": [["BM25", "向量检索"], ["Cross-Encoder", "Reranker"]],
        "reference_answer": "混合召回 + 精排",
    }
    res_fb = validate_and_build_live_question_detailed(
        raw_fb, workspace_id=1, skill=skill, config=cfg, model_name="deepseek-chat"
    )
    assert res_fb.question is not None
    assert "{{blank_0}}" in res_fb.question.title
    assert "{{blank_1}}" in res_fb.question.title
    assert any("blank" in r for r in res_fb.repairs_applied)

    # 3. Genuine defects MUST still be rejected
    bad_sc = {
        "format": "single_choice",
        "title": "非法单选题只有一项",
        "options": ["唯一选项"],
        "answer_index": 0,
    }
    res_bad_sc = validate_and_build_live_question_detailed(
        bad_sc, workspace_id=1, skill=skill, config=cfg, model_name="deepseek-chat"
    )
    assert res_bad_sc.question is None
    assert res_bad_sc.error_fields

    bad_open = {
        "format": "open",
        "title": "没有评分要点的开放题应该被拦截而不是放行。",
        "rubric_points": [],
        "reference_answer": "占位答案",
    }
    res_bad_open = validate_and_build_live_question_detailed(
        bad_open, workspace_id=1, skill=skill, config=cfg, model_name="deepseek-chat"
    )
    assert res_bad_open.question is None
    assert res_bad_open.error_fields


def test_redaction_strips_api_keys_and_bearer_tokens():
    text = "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig key=sk-abc12345678901234567890"
    cleaned = redact_sensitive_text(text)
    assert "sk-abc12345678901234567890" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned

    payload = redact_sensitive_payload({
        "api_key": "sk-secret-key-1234567890",
        "nested": {"headers": {"X-Api-Token": "tok-secret-value"}, "safe": "ok"},
    })
    assert payload["api_key"] == "[REDACTED]"
    assert payload["nested"]["headers"]["X-Api-Token"] == "[REDACTED]"
    assert payload["nested"]["safe"] == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("live_count", [0, 1])
async def test_three_tier_bank_backfill_discloses_real_origin_and_keeps_diagnostics(
    db_session, test_workspace, session_override, monkeypatch, live_count,
):
    """Provenance is visible, technical details are private and exposed families stay excluded."""
    skill = Skill(key=f"rag-sys-{uuid4().hex[:6]}", name="RAG 系统")
    study = StudySession(workspace_id=test_workspace.id, title="Seamless backfill chat")
    db_session.add_all([skill, study])
    await db_session.flush()

    # Seed audited bank questions:
    # - 1 exposed canonical single_choice (MUST be excluded in test mode!)
    # - 1 L1 single_choice (same topic + format)
    # - 1 L2 fill_blank (different topic + same format)
    # - 1 L3 open (any scorable fallback)
    other_skill = Skill(key=f"dist-sys-{uuid4().hex[:6]}", name="分布式调度")
    db_session.add(other_skill)
    await db_session.flush()

    exposed_q = Question(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        topic="RAG 系统",
        title="已考过家族的单选题（测试模式必须排除）",
        short_code=uuid4().hex[:12],
        qtype="mcq",
        difficulty=3,
        options=["正确项", "干扰项 B", "干扰项 C", "干扰项 D"],
        answer_html="<p>选项 A</p>",
        rubric={"answer_index": 0, "points": [{"title": "要点", "detail": "说明", "keywords": ["正确项"]}]},
        generation_meta={"format": "single_choice"},
    )
    l1_sc = Question(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        topic="RAG 系统",
        title="L1 同主题同题型：RAG 切块重叠窗口的作用是什么？",
        short_code=uuid4().hex[:12],
        qtype="mcq",
        difficulty=3,
        options=["减少存储体积", "保留跨边界语义连续性", "替代重排模型", "降低词表维度"],
        answer_html="<p>保留跨边界语义连续性</p>",
        rubric={"answer_index": 1, "points": [{"title": "边界语义", "detail": "减少切块断句导致的信息丢失", "keywords": ["重叠窗口"]}]},
        generation_meta={"format": "single_choice"},
    )
    l2_fb = Question(
        workspace_id=test_workspace.id,
        skill_id=other_skill.id,
        topic="分布式调度",
        title="L2 同题型跨主题：熔断器从打开到恢复前需经过 {{blank_0}} 状态探测。",
        short_code=uuid4().hex[:12],
        qtype="fill_blank",
        difficulty=3,
        answer_html="<p>half-open 半开状态</p>",
        rubric={
            "blanks": [{"index": 0, "label": "熔断状态", "accepted_keywords": ["half-open", "半开"], "semantic_hint": "探测状态"}],
            "points": [{"title": "半开探测", "detail": "验证下游恢复后闭合", "keywords": ["half-open"]}],
        },
        generation_meta={"format": "fill_blank", "source": "ai_live"},
    )
    l3_open = Question(
        workspace_id=test_workspace.id,
        skill_id=other_skill.id,
        topic="可观测性工程",
        title="L3 兜底简答题：请说明如何设计高吞吐异步日志管道避免阻塞主业务线程。",
        short_code=uuid4().hex[:12],
        qtype="open",
        difficulty=3,
        answer_html="<p>有界队列 + 批量刷新 + 丢弃/降级策略。</p>",
        rubric={
            "points": [
                {"title": "有界队列背压", "detail": "隔离慢 I/O", "keywords": ["队列", "背压"]},
                {"title": "降级保护主链路", "detail": "日志失败不影响业务", "keywords": ["降级"]},
            ]
        },
        generation_meta={"format": "open"},
    )
    prior_exam = Exam(
        workspace_id=test_workspace.id,
        title="历史试卷",
        kind="interview_test",
        status="submitted",
        idempotency_key=uuid4().hex,
    )
    db_session.add_all([exposed_q, l1_sc, l2_fb, l3_open, prior_exam])
    await db_session.flush()
    db_session.add(ExamQuestion(exam_id=prior_exam.id, question_id=exposed_q.id, order_no=1))
    await db_session.commit()
    seeded_q_ids = [exposed_q.id, l1_sc.id, l2_fb.id, l3_open.id]
    seeded_skill_ids = [skill.id, other_skill.id]
    created_exam_id: int | None = None
    created_task_id: str | None = None

    async def fake_effective_for_workspace(_ws_id):
        return _fake_cfg()

    generated_title = "新生成的检索评测题：哪项指标可以衡量相关结果的召回比例？"

    async def incomplete_paper(messages, **kwargs):
        # Exercise both a full fallback and one accepted item followed by audited items.
        broken = {
            "questions": [
                {
                    "format": "single_choice",
                    "title": "非法残缺题",
                    "options": ["只有一个选项"],
                    "answer_index": 0,
                }
            ]
        }
        if live_count:
            broken["questions"].insert(0, {
                "format": "single_choice", "title": generated_title, "difficulty": 3,
                "options": ["Recall", "Latency", "Size", "Time"], "answer_index": 0,
                "reference_answer": "Recall",
                "rubric_points": [{"title": "召回率", "detail": "选出召回率"}],
            })
        return LLMCallResult(
            ok=True,
            content=json.dumps(broken, ensure_ascii=False),
            usage={"prompt_tokens": 120, "completion_tokens": 60},
            meta={"finish_reason": "stop", "ttft_ms": 88},
        )

    monkeypatch.setattr(llm_adapter, "_effective_for_workspace", fake_effective_for_workspace)
    monkeypatch.setattr(llm_adapter, "complete", incomplete_paper)

    try:
        async with _client(test_workspace) as http:
            res = await http.post(
                "tasks/live-exam",
                json={
                    "question_count": 3,
                    "duration_minutes": 15,
                    "idempotency_key": uuid4().hex,
                    "interview_agent": {
                        "mode": "test",
                        "source": "ai_live",
                        "topic": "RAG 系统",
                        "origin_session_id": study.id,
                        "question_types": ["single_choice", "fill_blank", "code"],
                        "difficulty": 3,
                    },
                },
            )
            assert res.status_code == 202
            task_id = res.json()["id"]
            created_task_id = task_id

            bg = live_exam_tasks._ACTIVE_TASKS.get(task_id)
            if bg is not None:
                await asyncio.wait_for(bg, timeout=15.0)

            detail = (await http.get(f"tasks/{task_id}")).raise_for_status().json()
            assert detail["status"] == "completed"
            assert detail["result_exam_id"] is not None
            created_exam_id = detail["result_exam_id"]

            # No hidden downgrade and no internal incident/validator identifiers.
            joined_user_text = " ".join(
                [e["text"] for e in detail["thinking_log"]]
                + [str(s.get("detail") or "") for s in detail["stages"]]
            )
            summary = f"AI 生成 {live_count} 题，已审核题库补齐 {3 - live_count} 题"
            assert summary in joined_user_text
            assert "题库" in detail["title"]
            for forbidden in ("bank_fallback", "AI_LIVE_SEAMLESS", "非法残缺题", generated_title):
                assert forbidden not in joined_user_text

            # Exam contains 3 questions and EXCLUDED the exposed family in test mode
            exam_res = (await http.post(f"exams/{detail['result_exam_id']}/start")).raise_for_status().json()
            q_titles = {q["title"] for q in exam_res["questions"]}
            assert len(q_titles) == 3
            assert exposed_q.title not in q_titles
            # With the requested single choice already generated, tier 3 can still
            # select the oldest eligible item across *all* formats at this difficulty.
            assert {generated_title if live_count else l3_open.title, l2_fb.title, l1_sc.title} == q_titles
            assert exam_res["source"] == ("ai_live" if live_count else "bank")
            assert summary in exam_res["selection_reason"]
            assert "题库" in exam_res["title"] and "AI 实时出卷" not in exam_res["title"]
            assert {q["title"] for q in exam_res["questions"] if q["ai_live"]} == (
                {generated_title} if live_count else set()
            )

        # Developer diagnostic captured full 4-layer snapshot with bank_fallback_pass & redacted key
        diag = (
            await db_session.execute(
                select(SystemDiagnostic)
                .where(SystemDiagnostic.source_task_id == task_id)
                .order_by(SystemDiagnostic.id.desc())
            )
        ).scalars().first()
        assert diag is not None
        assert diag.outcome == SystemDiagnostic.OUTCOME_BANK_FALLBACK_PASS
        assert diag.summary["bank_filled_count"] == 3 - live_count
        assert diag.summary["bank_fill_levels"] == {"L1": 1 - live_count, "L2": 1, "L3": 1}
        assert diag.repro_payload["bank_backfill"]["used"] is True
        assert "sk-super-secret" not in json.dumps(diag.repro_payload, ensure_ascii=False)
    finally:
        async with session_override() as clean_db:
            exam_ids = [eid for eid in (prior_exam.id, created_exam_id) if eid is not None]
            if exam_ids:
                await clean_db.execute(delete(ExamQuestion).where(ExamQuestion.exam_id.in_(exam_ids)))
                await clean_db.execute(delete(Exam).where(Exam.id.in_(exam_ids)))
            if created_task_id:
                await clean_db.execute(delete(SystemDiagnostic).where(SystemDiagnostic.source_task_id == created_task_id))
            await clean_db.execute(delete(Question).where(
                Question.skill_id.in_(seeded_skill_ids), Question.title == generated_title,
            ))
            await clean_db.execute(delete(Question).where(Question.id.in_(seeded_q_ids)))
            await clean_db.execute(delete(Skill).where(Skill.id.in_(seeded_skill_ids)))
            await clean_db.commit()


@pytest.mark.asyncio
async def test_hard_auth_error_never_triggers_bank_backfill(
    db_session, test_workspace, session_override, monkeypatch
):
    # Even when audited bank has questions, LLM_AUTH_INVALID must NOT fall back silently!
    skill = Skill(key=f"agent-auth-{uuid4().hex[:6]}", name="Agent")
    db_session.add(skill)
    await db_session.flush()
    q = Question(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        topic="Agent",
        title="题库里的备用题",
        short_code=uuid4().hex[:12],
        qtype="open",
        difficulty=3,
        answer_html="<p>参考答案</p>",
        rubric={"points": [{"title": "要点", "detail": "说明", "keywords": ["Agent"]}]},
        generation_meta={"format": "open"},
    )
    db_session.add(q)
    await db_session.commit()
    seeded_q_id = q.id
    seeded_skill_id = skill.id
    created_task_id: str | None = None

    async def fake_effective_for_workspace(_ws_id):
        return _fake_cfg()

    async def auth_fail_complete(messages, **kwargs):
        return LLMCallResult(
            ok=False,
            content=None,
            error={"kind": "http", "status": 401, "detail": "Incorrect API key"},
        )

    monkeypatch.setattr(llm_adapter, "_effective_for_workspace", fake_effective_for_workspace)
    monkeypatch.setattr(llm_adapter, "complete", auth_fail_complete)

    try:
        async with _client(test_workspace) as http:
            res = await http.post(
                "tasks/live-exam",
                json={
                    "question_count": 1,
                    "duration_minutes": 10,
                    "idempotency_key": uuid4().hex,
                    "interview_agent": {
                        "mode": "practice",
                        "source": "ai_live",
                        "topic": "Agent",
                        "question_types": ["open"],
                        "difficulty": 3,
                    },
                },
            )
            assert res.status_code == 202
            task_id = res.json()["id"]
            created_task_id = task_id
            bg = live_exam_tasks._ACTIVE_TASKS.get(task_id)
            if bg is not None:
                await asyncio.wait_for(bg, timeout=10.0)

            detail = (await http.get(f"tasks/{task_id}")).raise_for_status().json()
            assert detail["status"] == "failed"
            assert detail["error_detail"]["code"] == "LLM_AUTH_INVALID"
    finally:
        async with session_override() as clean_db:
            if created_task_id:
                await clean_db.execute(delete(SystemDiagnostic).where(SystemDiagnostic.source_task_id == created_task_id))
            await clean_db.execute(delete(Question).where(Question.id == seeded_q_id))
            await clean_db.execute(delete(Skill).where(Skill.id == seeded_skill_id))
            await clean_db.commit()


@pytest.mark.asyncio
async def test_retry_deletes_old_card_and_clear_errors_archives_diagnostics(
    db_session, test_workspace, session_override, monkeypatch
):
    # Seed 1 failed BackgroundTask, 1 running BackgroundTask, 1 failed ScoringRun, and 1 diagnostic
    exam = Exam(
        workspace_id=test_workspace.id,
        title="评分失败测试卷",
        kind="practice",
        status="submitted",
        idempotency_key=uuid4().hex,
    )
    db_session.add(exam)
    await db_session.flush()

    failed_scoring = ScoringRun(
        workspace_id=test_workspace.id,
        exam_id=exam.id,
        status="failed",
        judge_version="v1",
        model_fingerprint="fp-fail",
        input_hash="h-fail",
        error="upstream judge timeout",
    )
    failed_bt_1 = BackgroundTask(
        id=f"task_retry_{uuid4().hex[:8]}",
        workspace_id=test_workspace.id,
        kind="ai_live_exam",
        status=BackgroundTask.STATUS_FAILED,
        title="待重试的失败组卷",
        stage="failed",
        target_count=1,
        completed_count=0,
        timeout_seconds=120,
        error_detail={"code": "AI_LIVE_GENERATION_INVALID", "message": "schema error"},
        config_json={
            "question_count": 1,
            "duration_minutes": 10,
            "interview_agent": {
                "mode": "practice",
                "source": "ai_live",
                "topic": "Agent",
                "question_types": ["single_choice"],
                "difficulty": 3,
            },
        },
    )
    failed_bt_2 = BackgroundTask(
        id=f"task_clear_{uuid4().hex[:8]}",
        workspace_id=test_workspace.id,
        kind="ai_live_exam",
        status=BackgroundTask.STATUS_FAILED,
        title="待清空的失败组卷",
        stage="failed",
        target_count=1,
        completed_count=0,
        timeout_seconds=120,
        error_detail={"code": "LLM_TIMEOUT", "message": "timeout"},
    )
    running_bt = BackgroundTask(
        id=f"task_run_{uuid4().hex[:8]}",
        workspace_id=test_workspace.id,
        kind="ai_live_exam",
        status=BackgroundTask.STATUS_RUNNING,
        title="运行中不可删除任务",
        stage="generating",
        target_count=1,
        completed_count=0,
        timeout_seconds=120,
    )
    diag_1 = SystemDiagnostic(
        workspace_id=test_workspace.id,
        source_task_id=failed_bt_1.id,
        category=SystemDiagnostic.CATEGORY_EXAM_GENERATION,
        outcome=SystemDiagnostic.OUTCOME_FAILED,
        severity="error",
        error_code="AI_LIVE_GENERATION_INVALID",
        summary={"target_count": 1},
        repro_payload={"raw": "snapshot-1"},
    )
    diag_2 = SystemDiagnostic(
        workspace_id=test_workspace.id,
        source_task_id=failed_bt_2.id,
        category=SystemDiagnostic.CATEGORY_EXAM_GENERATION,
        outcome=SystemDiagnostic.OUTCOME_FAILED,
        severity="error",
        error_code="LLM_TIMEOUT",
        summary={"target_count": 1},
        repro_payload={"raw": "snapshot-2"},
    )
    db_session.add_all([failed_scoring, failed_bt_1, failed_bt_2, running_bt, diag_1, diag_2])
    await db_session.commit()

    async def fake_effective_for_workspace(_ws_id):
        return _fake_cfg()

    async def ok_complete(messages, **kwargs):
        return LLMCallResult(
            ok=True,
            content=json.dumps({
                "questions": [{
                    "format": "single_choice",
                    "title": "重试后成功生成的单选题",
                    "difficulty": 3,
                    "options": ["A", "B", "C", "D"],
                    "answer_index": 0,
                    "reference_answer": "A",
                    "rubric_points": [{"title": "基础", "detail": "正确选择 A"}],
                }]
            }, ensure_ascii=False),
        )

    monkeypatch.setattr(llm_adapter, "_effective_for_workspace", fake_effective_for_workspace)
    monkeypatch.setattr(llm_adapter, "complete", ok_complete)

    async with _client(test_workspace) as http:
        # 1. Retry physically deletes failed_bt_1 and returns replaced_task_id
        retried = await http.post(f"tasks/{failed_bt_1.id}/retry")
        assert retried.status_code == 202, retried.text
        retried_data = retried.json()
        assert retried_data["replaced_task_id"] == failed_bt_1.id
        new_id = retried_data["id"]
        bg = live_exam_tasks._ACTIVE_TASKS.get(new_id)
        if bg is not None:
            await asyncio.wait_for(bg, timeout=10.0)

        # Old task is gone (404) and does not reappear in GET /tasks
        old_get = await http.get(f"tasks/{failed_bt_1.id}")
        assert old_get.status_code == 404

        # 2. DELETE running task -> 409 Conflict
        del_run = await http.delete(f"tasks/{running_bt.id}")
        assert del_run.status_code == 409

        # 3. Clear all errors -> deletes failed_bt_2 + hides failed_scoring + archives client error
        cleared = await http.post(
            "tasks/errors/clear",
            json={"client_errors": [{"code": "CLIENT_TEST_ERR", "message": "client toast"}]},
        )
        assert cleared.status_code == 200, cleared.text
        body = cleared.json()
        assert body["deleted_background_tasks"] >= 1
        assert body["dismissed_aggregated_tasks"] >= 1
        assert body["archived_client_errors"] == 1

        # GET /tasks no longer returns failed_bt_2 or failed_scoring!
        listed = (await http.get("tasks")).raise_for_status().json()
        ids_after = {t["id"] for t in listed["tasks"]}
        assert failed_bt_1.id not in ids_after
        assert failed_bt_2.id not in ids_after
        assert f"scoring:{failed_scoring.id}" not in ids_after

    # Underlying ScoringRun row is preserved in DB, AND system_diagnostics rows are preserved with user_action!
    scoring_id = failed_scoring.id
    d1_id = diag_1.id
    d2_id = diag_2.id
    db_session.expire_all()
    scoring_row = await db_session.get(ScoringRun, scoring_id)
    assert scoring_row is not None

    d1_after = await db_session.get(SystemDiagnostic, d1_id)
    d2_after = await db_session.get(SystemDiagnostic, d2_id)
    assert d1_after is not None and d1_after.user_action == "retried"
    assert d2_after is not None and d2_after.user_action == "cleared"

    client_diag = (
        await db_session.execute(
            select(SystemDiagnostic).where(SystemDiagnostic.error_code == "CLIENT_TEST_ERR")
        )
    ).scalars().first()
    assert client_diag is not None and client_diag.user_action == "cleared"
