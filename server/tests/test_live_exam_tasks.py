"""Tests for resilient streaming AI Live Exam background tasks, deadlock fix, and unified Task Center."""
from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import exams, tasks as tasks_api
from app.config import get_settings
from app.main import app
from app.models import (
    AgentMetric,
    BackgroundTask,
    Exam,
    PodcastEpisode,
    PodcastSource,
    Project,
    ProjectAnalysis,
    Question,
    ScoringRun,
    Skill,
    StudySession,
)
from app.domains.assessment import live_tasks as live_exam_tasks
from app.ai.llm.adapter import LLMCallResult
from app.ai.llm.adapter import adapter as llm_adapter


def _client(workspace, token: str | None = None, lang: str = "zh") -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test/api/v1/",
        headers={
            "X-Api-Token": token or get_settings().api_token,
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
        "api_key": "sk-test-live-exam",
    }


def _valid_single_choice(idx: int) -> dict:
    return {
        "format": "single_choice",
        "title": f"RAG 检索召回优化问题 #{idx}：针对长文档场景哪种策略最能平衡高召回与低噪声？",
        "difficulty": 3,
        "options": [
            "仅做定长 2048 token 切分且不重排",
            "采用混合检索（BM25+向量）配合 Cross-Encoder 重排与上下文窗口扩展",
            "把整库拼接到 Prompt 中不做检索",
            "随机丢弃低相似度文本块",
        ],
        "answer_index": 1,
        "answer_indices": None,
        "blanks": None,
        "code_snippet": None,
        "rubric_points": [
            {"title": "混合检索与重排协同", "detail": "BM25+向量召回加 Cross-Encoder 精排", "keywords": ["BM25", "Cross-Encoder"]},
        ],
        "reference_answer": "混合检索兼顾词法精确匹配与语义泛化，Cross-Encoder 重排可显著提升 Top-K 精度。",
        "advice": "注意对比召回率与延迟预算。",
    }


def _valid_fill_blank(idx: int) -> dict:
    return {
        "format": "fill_blank",
        "title": f"在 ReAct Agent 执行循环 #{idx} 中，每次工具调用结束后需将工具输出作为 {{{{blank_0}}}} 写回上下文，并检查 {{{{blank_1}}}} 上限以防死循环。",
        "difficulty": 3,
        "options": None,
        "answer_index": None,
        "answer_indices": None,
        "blanks": [
            {"label": "工具反馈槽位", "accepted_keywords": ["Observation", "observation"], "semantic_hint": "工具执行返回结果"},
            {"label": "步数保护阈值", "accepted_keywords": ["max_steps", "最大步数"], "semantic_hint": "防止死循环上限"},
        ],
        "code_snippet": None,
        "rubric_points": [
            {"title": "Observation 回填与步数保护", "detail": "准确理解 ReAct 状态闭环与终止条件", "keywords": ["Observation", "max_steps"]},
        ],
        "reference_answer": "Observation 为模型提供工具真实反馈，max_steps 防止无限工具调用。",
        "advice": "结合真实工具超时熔断机制理解。",
    }


def _valid_open(idx: int) -> dict:
    return {
        "format": "open",
        "title": f"请设计一套多 Agent 并发任务编排容错方案 #{idx}，说明超时控制、部分失败补齐与幂等持久化要点。",
        "difficulty": 4,
        "options": None,
        "answer_index": None,
        "answer_indices": None,
        "blanks": None,
        "code_snippet": None,
        "rubric_points": [
            {"title": "并发隔离与背压限流", "detail": "限制工作区并发槽位并给出明确 429 反馈", "keywords": ["并发", "背压", "429"]},
            {"title": "部分成功保留与定向重试", "detail": "逐项校验保留合法结果，仅补齐缺失项", "keywords": ["部分成功", "重试", "幂等"]},
        ],
        "reference_answer": "通过有界并发、逐项校验保留、短事务检查点及幂等落库保证端到端可靠性。",
        "advice": "避免把数据库行锁跨过外部 LLM 调用。",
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


def test_dynamic_timeout_and_batch_planning():
    assert live_exam_tasks.dynamic_timeout_seconds(1) == 180
    assert live_exam_tasks.dynamic_timeout_seconds(2) == 180
    assert live_exam_tasks.dynamic_timeout_seconds(5) == 450
    assert live_exam_tasks.dynamic_timeout_seconds(20) == 1800

    batches = live_exam_tasks.plan_batches(
        {"single_choice": 8, "fill_blank": 6, "open": 6},
        batch_size=6,
    )
    assert len(batches) == 4
    assert all(1 <= sum(b.values()) <= 6 for b in batches)
    total_by_fmt: dict[str, int] = {}
    for b in batches:
        for k, v in b.items():
            total_by_fmt[k] = total_by_fmt.get(k, 0) + v
    assert total_by_fmt == {"single_choice": 8, "fill_blank": 6, "open": 6}


@pytest.mark.asyncio
async def test_sync_ai_live_exam_does_not_deadlock_with_real_agent_metric(
    db_session, test_workspace, session_override, monkeypatch
):
    """Regression test: POST /exams (source=ai_live) must NOT hold workspaces FOR UPDATE across LLM + _record_metric."""
    study = StudySession(workspace_id=test_workspace.id, title="Deadlock regression chat")
    skill = Skill(key=f"ai-eng-{uuid4().hex[:8]}", name="AI Agent Engineering")
    db_session.add_all([study, skill])
    await db_session.commit()

    async def fake_effective():
        return _fake_cfg()

    async def fake_complete(messages, **kwargs):
        # Invoke the REAL _record_metric which opens a second SessionLocal connection
        # and inserts into agent_metrics (FK -> workspaces(id) FOR KEY SHARE).
        # Before the deadlock fix, this hung forever waiting on workspaces FOR UPDATE.
        await llm_adapter._record_metric(
            kind="ai_live_exam",
            provider="deepseek",
            model="deepseek-chat",
            duration_ms=42,
            ttft_ms=15,
            usage={"prompt_tokens": 120, "completion_tokens": 180},
            ok=True,
            error_kind=None,
            finish_reason="stop",
            stream=False,
            session=None,
            cost_cny=None,
            cost_basis="TOKEN_ONLY",
            billing_call_id=f"call_{uuid4().hex[:12]}",
            workspace_id=test_workspace.id,
        )
        payload = {"questions": [_valid_single_choice(1), _valid_open(2)]}
        return LLMCallResult(
            ok=True,
            content=json.dumps(payload, ensure_ascii=False),
            usage={"prompt_tokens": 120, "completion_tokens": 180},
        )

    monkeypatch.setattr(llm_adapter, "_effective", fake_effective)
    monkeypatch.setattr(llm_adapter, "complete", fake_complete)

    async with _client(test_workspace) as http:
        res = await asyncio.wait_for(
            http.post(
                "exams",
                json={
                    "kind": "bank_exam",
                    "idempotency_key": uuid4().hex,
                    "question_count": 2,
                    "duration_minutes": 15,
                    "interview_agent": {
                        "mode": "practice",
                        "source": "ai_live",
                        "topic": "RAG 与多 Agent 容错",
                        "origin_session_id": study.id,
                        "question_types": ["single_choice", "open"],
                        "difficulty": 3,
                    },
                },
            ),
            timeout=10.0,
        )
        assert res.status_code == 200, res.text
        created = res.json()
        assert len(created["questions"]) == 2
        assert created["origin_session_id"] == study.id
        assert all(q["skill"] == "未归属能力域" for q in created["questions"])

    metric_count = await db_session.scalar(
        select(func.count()).select_from(AgentMetric).where(AgentMetric.workspace_id == test_workspace.id)
    )
    assert (metric_count or 0) >= 1


@pytest.mark.asyncio
async def test_async_live_exam_streams_safe_progress_and_persists_exam(
    db_session, test_workspace, session_override, monkeypatch
):
    study = StudySession(workspace_id=test_workspace.id, title="Live streaming exam chat")
    # A matching global / other-workspace Skill is not evidence for this workspace.
    db_session.add_all([study, Skill(key=uuid4().hex, name="RAG 与多 Agent")])
    await db_session.commit()

    async def fake_effective():
        return _fake_cfg()

    async def fake_complete(messages, **kwargs):
        on_reasoning = kwargs.get("on_reasoning")
        on_content = kwargs.get("on_content")
        if on_reasoning:
            await on_reasoning(
                "分析主题 RAG 检索与 Agent 状态机，规划先出一道高频单选题再出一道工程架构简答题，确保贴近真实面试场景并带完整评分点。"
            )
        payload = {"questions": [_valid_single_choice(1), _valid_open(2)]}
        raw = json.dumps(payload, ensure_ascii=False)
        if on_content:
            # Feed in small chunks to exercise incremental JSON question scanner
            step = 48
            for i in range(0, len(raw), step):
                await on_content(raw[i : i + step])
                await asyncio.sleep(0.005)
        return LLMCallResult(ok=True, content=raw, usage={"prompt_tokens": 100, "completion_tokens": 200})

    monkeypatch.setattr(llm_adapter, "_effective", fake_effective)
    monkeypatch.setattr(llm_adapter, "complete", fake_complete)

    async with _client(test_workspace) as http:
        created_res = await http.post(
            "tasks/live-exam",
            json={
                "question_count": 2,
                "duration_minutes": 12,
                "idempotency_key": uuid4().hex,
                "interview_agent": {
                    "mode": "practice",
                    "source": "ai_live",
                    "topic": "RAG 与多 Agent",
                    "origin_session_id": study.id,
                    "question_types": ["single_choice", "open"],
                    "difficulty": 3,
                },
            },
        )
        assert created_res.status_code == 202, created_res.text
        task = created_res.json()
        task_id = task["id"]
        assert task["timeout_seconds"] == 180
        assert task["target_count"] == 2
        assert task["origin_session_id"] == study.id

        # Stream SSE events until terminal
        events: list[tuple[str, dict]] = []
        async with http.stream("GET", f"tasks/{task_id}/stream") as stream_res:
            assert stream_res.status_code == 200
            current_event = "message"
            async for line in stream_res.aiter_lines():
                if line.startswith("event:"):
                    current_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data = json.loads(line.split(":", 1)[1].strip())
                    events.append((current_event, data))
                    if current_event in ("completed", "failed", "cancelled"):
                        break

        event_names = [e[0] for e in events]
        assert "snapshot" in event_names
        final_payload = events[-1][1]
        assert final_payload["status"] == "completed", final_payload
        assert final_payload["completed_count"] == 2
        assert final_payload["result_exam_id"] is not None
        assert final_payload["result_url"] == f"/exam/{final_payload['result_exam_id']}"
        log_kinds = {entry["kind"] for entry in final_payload["thinking_log"]}
        assert "plan" in log_kinds
        assert "stream" in log_kinds
        assert "reasoning" not in log_kinds
        for _event, payload in events:
            public = json.dumps(payload, ensure_ascii=False)
            assert "分析主题 RAG 检索" not in public
            assert "RAG 检索召回优化问题" not in public
            assert "并发任务编排容错方案" not in public
            assert "Exam #" not in public and "试卷 #" not in public

        # Persisted exam is immediately loadable
        exam_res = await http.get(f"exams/{final_payload['result_exam_id']}")
        assert exam_res.status_code == 200
        exam_json = exam_res.json()
        assert len(exam_json["questions"]) == 2
        assert exam_json["origin_session_id"] == study.id
        assert all(q["skill"] == "未归属能力域" for q in exam_json["questions"])


@pytest.mark.asyncio
async def test_repair_an_empty_ide_without_replacing_an_accepted_question(
    test_workspace, session_override, monkeypatch
):
    from app.domains.assessment.exams import LIVE_EXAM_FORMAT_EXAMPLES

    calls = []
    code = LIVE_EXAM_FORMAT_EXAMPLES["code"]
    valid = _valid_open(1)

    async def effective():
        return _fake_cfg()

    async def complete(messages, **kwargs):
        request = json.loads(messages[-1]["content"])
        calls.append(request)
        if len(calls) == 1:
            items = [valid, dict(code, code_snippet=code["starter_code"], starter_code=None)]
        else:
            items = [code]
        raw = json.dumps({"questions": items}, ensure_ascii=False)
        if kwargs.get("on_content"):
            await kwargs["on_content"](raw)
        return LLMCallResult(ok=True, content=raw, usage={"prompt_tokens": 150, "completion_tokens": 300})

    monkeypatch.setattr(llm_adapter, "_effective", effective)
    monkeypatch.setattr(llm_adapter, "complete", complete)
    async with _client(test_workspace) as http:
        response = await http.post("tasks/live-exam", json={
            "question_count": 2,
            "duration_minutes": 25,
            "idempotency_key": uuid4().hex,
            "interview_agent": {
                "mode": "test", "source": "ai_live", "topic": "并发控制",
                "question_mix": {"open": 1, "code": 1},
            },
        })
        task = response.raise_for_status().json()["id"]
        bg = live_exam_tasks._ACTIVE_TASKS.get(task)
        if bg is not None:
            await asyncio.wait_for(bg, timeout=10.0)
        detail = (await http.get(f"tasks/{task}")).raise_for_status().json()
        assert detail["status"] == "completed" and detail["retry_round"] == 1
        assert len(calls) == 2 and calls[1]["question_mix"] == {"code": 1}
        assert calls[1]["avoid_duplicate_titles"] == [valid["title"]]
        assert "starter_code" in " ".join(calls[1]["previous_validation_issues_to_fix"])
        exam = (await http.get(f"exams/{detail['result_exam_id']}")).raise_for_status().json()
        by_title = {q["title"]: q for q in exam["questions"]}
        assert set(by_title) == {valid["title"], code["title"]}
        assert by_title[code["title"]]["starter_code"] == code["starter_code"]
        assert by_title[code["title"]]["code_snippet"] == code["code_snippet"]


@pytest.mark.asyncio
async def test_partial_success_auto_recovery_retains_valid_and_regenerates_missing(
    db_session, test_workspace, session_override, monkeypatch
):
    """Round 1 yields 4 valid + 2 malformed items; engine retains the 4 valid and auto-regenerates only 2."""
    study = StudySession(workspace_id=test_workspace.id, title="Partial recovery chat")
    db_session.add(study)
    await db_session.commit()

    calls: list[dict] = []

    async def fake_effective():
        return _fake_cfg()

    async def fake_complete(messages, **kwargs):
        user_payload = json.loads(messages[-1]["content"])
        calls.append(user_payload)
        on_content = kwargs.get("on_content")

        if len(calls) == 1:
            # Round 1: 6 requested (2 single_choice, 2 fill_blank, 2 open)
            # Return 4 valid + 2 broken (broken fill_blank with no ___, broken single_choice with 1 option)
            raw_questions = [
                _valid_single_choice(1),
                {
                    "format": "single_choice",
                    "title": "残缺单选题",
                    "stem": "只有一个选项的非法题",
                    "difficulty": 3,
                    "options": ["仅有一个选项"],
                    "answer_index": 0,
                    "answer_explanation": "broken",
                },
                _valid_fill_blank(1),
                {
                    "format": "fill_blank",
                    "title": "缺少空槽的填空题",
                    "stem": "这段题干里故意没有下划线占位符导致校验不通过。",
                    "difficulty": 3,
                    "blanks": [["A"]],
                    "answer_explanation": "broken",
                },
                _valid_open(1),
                _valid_open(2),
            ]
        else:
            # Round 2: engine must ask ONLY for the 2 missing items (1 single_choice + 1 fill_blank)
            assert user_payload["total_questions"] == 2
            assert user_payload["question_mix"] == {"single_choice": 1, "fill_blank": 1}
            assert len(user_payload.get("avoid_duplicate_titles", [])) == 4
            assert user_payload.get("previous_validation_issues_to_fix")
            raw_questions = [_valid_single_choice(2), _valid_fill_blank(2)]

        raw = json.dumps({"questions": raw_questions}, ensure_ascii=False)
        if on_content:
            await on_content(raw)
        return LLMCallResult(ok=True, content=raw, usage={"prompt_tokens": 150, "completion_tokens": 300})

    monkeypatch.setattr(llm_adapter, "_effective", fake_effective)
    monkeypatch.setattr(llm_adapter, "complete", fake_complete)

    async with _client(test_workspace) as http:
        res = await http.post(
            "tasks/live-exam",
            json={
                "question_count": 6,
                "duration_minutes": 25,
                "idempotency_key": uuid4().hex,
                "interview_agent": {
                    "mode": "test",
                    "source": "ai_live",
                    "topic": "Agent 系统工程",
                    "origin_session_id": study.id,
                    "question_types": ["single_choice", "fill_blank", "open"],
                    "difficulty": 3,
                },
            },
        )
        assert res.status_code == 202
        task_id = res.json()["id"]
        assert res.json()["timeout_seconds"] == 540

        # Wait for background task to complete
        bg = live_exam_tasks._ACTIVE_TASKS.get(task_id)
        if bg is not None:
            await asyncio.wait_for(bg, timeout=10.0)

        detail = (await http.get(f"tasks/{task_id}")).raise_for_status().json()
        assert detail["status"] == "completed"
        assert detail["completed_count"] == 6
        assert detail["target_count"] == 6
        assert detail["retry_round"] == 1
        assert detail["result_exam_id"] is not None
        assert len(calls) == 2

        exam_res = (await http.get(f"exams/{detail['result_exam_id']}")).raise_for_status().json()
        assert len(exam_res["questions"]) == 6
        titles = {q["title"] for q in exam_res["questions"]}
        assert len(titles) == 6


@pytest.mark.asyncio
async def test_concurrency_limit_three_and_cancel_frees_slot(
    db_session, test_workspace, session_override, monkeypatch
):
    gate = asyncio.Event()

    async def fake_effective():
        return _fake_cfg()

    async def slow_complete(messages, **kwargs):
        await gate.wait()
        return LLMCallResult(
            ok=True,
            content=json.dumps({"questions": [_valid_single_choice(1)]}, ensure_ascii=False),
        )

    monkeypatch.setattr(llm_adapter, "_effective", fake_effective)
    monkeypatch.setattr(llm_adapter, "complete", slow_complete)

    def _payload():
        return {
            "question_count": 1,
            "idempotency_key": uuid4().hex,
            "interview_agent": {
                "mode": "practice",
                "source": "ai_live",
                "topic": "并发测试",
                "question_types": ["single_choice"],
                "difficulty": 3,
            },
        }

    async with _client(test_workspace) as http:
        ids = []
        requests = [_payload() for _ in range(3)]
        for body in requests:
            r = await http.post("tasks/live-exam", json=body)
            assert r.status_code == 202, r.text
            ids.append(r.json()["id"])

        # A transport retry is not a fourth paid generation.
        replay = await http.post("tasks/live-exam", json=requests[1])
        changed = await http.post("tasks/live-exam", json={**requests[1], "duration_minutes": 19})

        # 4th concurrent live exam must return 429 TASK_CONCURRENCY_LIMIT
        fourth = await http.post("tasks/live-exam", json=_payload())
        assert fourth.status_code == 429
        err = fourth.json()["error"]
        assert err["code"] == "TASK_CONCURRENCY_LIMIT"
        assert err["details"]["active_count"] == 3
        assert err["details"]["max_concurrent"] == 3

        # Cancel 1st task -> frees a slot immediately
        cancelled = (await http.post(f"tasks/{ids[0]}/cancel")).raise_for_status().json()
        assert cancelled["status"] == "cancelled"

        # Now 4th request succeeds
        fifth = await http.post("tasks/live-exam", json=_payload())
        assert fifth.status_code == 202, fifth.text

        # Release gate so remaining tasks finish cleanly
        gate.set()
        for tid in [*ids[1:], fifth.json()["id"]]:
            bg = live_exam_tasks._ACTIVE_TASKS.get(tid)
            if bg is not None:
                await asyncio.wait_for(bg, timeout=10.0)

        assert replay.status_code == 202
        assert replay.json()["id"] == ids[1]
        assert changed.status_code == 409
        finished = (await http.post("tasks/live-exam", json=requests[1])).raise_for_status().json()
        assert finished["id"] == ids[1] and finished["status"] == "completed"
        assert finished["result_exam_id"] is not None


@pytest.mark.asyncio
async def test_unified_task_list_retry_and_restart_recovery(
    db_session, test_workspace, session_override, monkeypatch
):
    # Seed 1 failed BackgroundTask, 1 running orphaned BackgroundTask, 1 ScoringRun, 1 ProjectAnalysis, 1 PodcastEpisode
    exam = Exam(
        workspace_id=test_workspace.id,
        title="Scoring test exam",
        kind="practice",
        status="submitted",
        idempotency_key=uuid4().hex,
    )
    proj = Project(
        workspace_id=test_workspace.id,
        name="RAG Platform",
        repo_url="https://example.test/demo/rag-platform",
        owner="demo",
        repo="rag-platform",
    )
    q_pod = Question(
        workspace_id=test_workspace.id,
        title="Agent 播客示例题",
        topic="agent",
        short_code=uuid4().hex[:12],
        qtype="open",
        difficulty=3,
    )
    db_session.add_all([exam, proj, q_pod])
    await db_session.flush()

    pod_src = PodcastSource(
        workspace_id=test_workspace.id,
        question_id=q_pod.id,
        question_code=q_pod.short_code,
        title=q_pod.title,
        topic="agent",
        source_type="curated",
        answer="Agent 播客参考回答",
        version="v1",
        series=False,
        language="zh",
    )
    db_session.add(pod_src)
    await db_session.flush()

    scoring = ScoringRun(
        workspace_id=test_workspace.id,
        exam_id=exam.id,
        status="running",
        judge_version="v1",
        model_fingerprint="fp-test",
        input_hash="h-test",
    )
    pa = ProjectAnalysis(
        workspace_id=test_workspace.id,
        project_id=proj.id,
        request_key=uuid4().hex,
        status="READY",
    )
    pod = PodcastEpisode(
        workspace_id=test_workspace.id,
        source_id=pod_src.id,
        part=1,
        title="Agent 通勤速听",
        status="generating",
    )
    orphan = BackgroundTask(
        id=f"task_orphan_{uuid4().hex[:8]}",
        workspace_id=test_workspace.id,
        kind="ai_live_exam",
        status=BackgroundTask.STATUS_RUNNING,
        title="孤儿组卷任务",
        stage="generating",
        target_count=5,
        completed_count=2,
        timeout_seconds=300,
    )
    failed = BackgroundTask(
        id=f"task_failed_{uuid4().hex[:8]}",
        workspace_id=test_workspace.id,
        kind="ai_live_exam",
        status=BackgroundTask.STATUS_FAILED,
        title="失败组卷任务",
        stage="failed",
        target_count=1,
        completed_count=0,
        timeout_seconds=120,
        config_json={
            "question_count": 1,
            "duration_minutes": 10,
            "interview_agent": {
                "mode": "practice",
                "source": "ai_live",
                "topic": "重试测试",
                "question_types": ["single_choice"],
                "difficulty": 3,
            },
        },
    )
    db_session.add_all([scoring, pa, pod, orphan, failed])
    await db_session.commit()
    orphan_id = orphan.id
    failed_id = failed.id

    # Startup recovery marks orphan as failed with TASK_INTERRUPTED_BY_RESTART
    recovered = await live_exam_tasks.recover_interrupted()
    assert recovered >= 1
    await db_session.refresh(orphan)
    orphan_after = orphan
    assert orphan_after is not None
    assert orphan_after.status == BackgroundTask.STATUS_FAILED
    assert orphan_after.error_detail["code"] == "TASK_INTERRUPTED_BY_RESTART"

    async def fake_effective():
        return _fake_cfg()

    async def fake_complete(messages, **kwargs):
        return LLMCallResult(
            ok=True,
            content=json.dumps({"questions": [_valid_single_choice(1)]}, ensure_ascii=False),
        )

    monkeypatch.setattr(llm_adapter, "_effective", fake_effective)
    monkeypatch.setattr(llm_adapter, "complete", fake_complete)

    async with _client(test_workspace) as http:
        listed = (await http.get("tasks")).raise_for_status().json()
        assert listed["concurrency"]["limit"] == 3
        sources = {t["source"] for t in listed["tasks"]}
        assert {"background_task", "exam_scoring", "project_analysis", "podcast"}.issubset(sources)

        # Retry the failed task -> spawns a brand-new 202 task and succeeds
        retried = await http.post(f"tasks/{failed_id}/retry")
        assert retried.status_code == 202, retried.text
        new_id = retried.json()["id"]
        assert new_id != failed_id
        bg = live_exam_tasks._ACTIVE_TASKS.get(new_id)
        if bg is not None:
            await asyncio.wait_for(bg, timeout=10.0)

        done_task = (await http.get(f"tasks/{new_id}")).raise_for_status().json()
        assert done_task["status"] == "completed"
        assert done_task["result_exam_id"] is not None

def test_legacy_task_progress_does_not_expose_private_generation_or_exam_identifiers():
    task = BackgroundTask(
        id="legacy", kind=BackgroundTask.KIND_AI_LIVE_EXAM, status="completed",
        stages_json=[{"key": "persisting", "status": "done", "detail": "Exam #928"}],
        thinking_log=[
            {"kind": "plan", "text": "2 questions", "ts_ms": 0},
            {"kind": "reasoning", "text": "private deliberation", "ts_ms": 1},
            {"kind": "stream", "text": "unreleased title", "ts_ms": 2},
            {"kind": "validate", "text": "invalid value: unreleased title", "ts_ms": 3},
            {"kind": "done", "text": "Exam #928", "ts_ms": 4},
        ],
    )
    public = live_exam_tasks.serialize_background_task(task)
    assert [x["kind"] for x in public["thinking_log"]] == ["plan"]
    assert not public["stages"][0]["detail"]
    assert task.stages_json[0]["detail"] == "Exam #928"
    assert len(task.thinking_log) == 5

def test_live_skill_needs_a_unique_workspace_match():
    from types import SimpleNamespace

    from app.domains.assessment.exams import _resolve_live_skill

    rows = [
        SimpleNamespace(skill=object(), key="rag", name="RAG 与上下文工程"),
        SimpleNamespace(skill=object(), key="prompt", name="提示词与上下文工程"),
    ]
    assert _resolve_live_skill(rows, "RAG") is rows[0].skill
    assert _resolve_live_skill(rows, " 提示词与上下文工程 ") is rows[1].skill
    assert _resolve_live_skill(rows, "上下文工程") is None
    assert _resolve_live_skill(rows, "数据库并发控制") is None
    assert _resolve_live_skill(rows, "") is None
    assert _resolve_live_skill([], "RAG") is None


def test_unmapped_score_is_not_a_named_priority_and_status_labels_stay_structured():
    from types import SimpleNamespace

    unknown = {"skill_key": "", "skill_name": "未归属能力域", "ratio": 0}
    exam = SimpleNamespace(summary={})
    diagnosis = exams._overall_diagnosis([unknown], exam, {})
    assert diagnosis["priority"] is None and not diagnosis["weak"]
    assert "未归属能力域" in diagnosis["conclusion"]
    mapped = {"skill_key": "rag", "skill_name": "检索", "ratio": 0.6}
    states = {"rag": SimpleNamespace(estimated_level=3.0, status="BELOW_TARGET")}
    mixed = exams._overall_diagnosis([unknown, mapped], exam, states)
    assert mixed["priority"]["status"] == "BELOW_TARGET"
    assert mixed["priority"]["skill_key"] == "rag"
    assert "BELOW_TARGET" not in mixed["priority"]["advice"]
    assert "UNKNOWN" not in exams._overall_diagnosis([mapped], exam, {})["conclusion"]
