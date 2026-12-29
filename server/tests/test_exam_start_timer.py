"""Tests for deferred exam timing: generated papers stay CREATED until explicitly started."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import exams
from app.config import get_settings
from app.domains.assessment.exams.note_mastery import build_note_mastery_loop_summary
from app.domains.assessment.expiration import sweep_expired_exams
from app.domains.assessment.plugin import create_exam_wf, get_exam_res
from app.main import app
from app.models import Event, Exam, Question, Skill, StudyNote, Workspace

pytestmark = pytest.mark.usefixtures("enrolled_default_owner")


@pytest.fixture
def factory(db_session, monkeypatch):
    maker = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def session_dependency():
        async with maker() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, exams.get_session, session_dependency)
    return maker


def _client(workspace: Workspace) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test/api/v1/",
        headers={
            "X-Api-Token": get_settings().api_token,
            "X-Workspace": workspace.slug,
            "Accept-Language": "zh-CN",
        },
    )


async def _seed_mcq(db_session, workspace: Workspace) -> tuple[Skill, Question]:
    skill = Skill(key="start-timer-" + uuid4().hex[:8], name="计时状态机")
    db_session.add(skill)
    await db_session.flush()
    q = Question(
        workspace_id=workspace.id,
        short_code="ST-" + uuid4().hex[:10],
        title="为什么试卷生成后不应立即开始倒计时？",
        topic="exam",
        skill_id=skill.id,
        qtype="mcq",
        difficulty=3,
        options=["避免组卷耗时与未开考等待白白消耗限时", "无影响"],
        rubric={"answer_index": 0, "max_points": 5},
        answer_html="<p>等考生点击开始考试后再计时。</p>",
    )
    db_session.add(q)
    await db_session.commit()
    return skill, q


@pytest.mark.asyncio
async def test_created_exam_does_not_start_timer_or_expire_until_explicit_start(
    db_session, test_workspace, factory,
):
    _skill, q = await _seed_mcq(db_session, test_workspace)
    async with _client(test_workspace) as http:
        created = (
            await http.post(
                "exams",
                json={
                    "kind": "bank_exam",
                    "question_count": 1,
                    "duration_minutes": 10,
                    "question_ids": [q.id],
                    "idempotency_key": f"start-gate-{uuid4().hex}",
                },
            )
        ).raise_for_status().json()
        exam_id = created["id"]
        assert created["status"] == Exam.STATUS_CREATED
        assert created["started_at"] is None
        assert created["deadline_at"] is None
        # Server-side anti-peek: stems, options, code, and short_code are withheld while CREATED.
        assert created["questions"][0]["title"] == ""
        assert created["questions"][0]["options"] is None
        assert created["questions"][0]["short_code"] is None
        assert created["questions"][0]["code_snippet"] is None
        assert created["questions"][0]["starter_code"] is None
        assert created["questions"][0]["qtype"] == "mcq"

        # Chat tool get_exam_res must not leak stem or reference answer while CREATED.
        res_created = await get_exam_res(db_session, SimpleNamespace(workspace_id=test_workspace.id), str(exam_id))
        assert res_created is not None and res_created["status"] == Exam.STATUS_CREATED
        assert "question" not in res_created and "restricted_reason" in res_created
        assert q.title not in json.dumps(res_created, ensure_ascii=False)
        assert "等考生点击开始考试后再计时" not in json.dumps(res_created, ensure_ascii=False)

        # Even if created_at is hours in the past, CREATED exam NEVER expires via detail, list, or worker sweep.
        old_created = datetime.now(timezone.utc) - timedelta(hours=6)
        await db_session.execute(update(Exam).where(Exam.id == exam_id).values(created_at=old_created))
        await db_session.commit()

        assert await sweep_expired_exams(factory) == 0
        detail = (await http.get(f"exams/{exam_id}")).raise_for_status().json()
        assert detail["status"] == Exam.STATUS_CREATED
        assert detail["started_at"] is None and detail["deadline_at"] is None
        assert detail["questions"][0]["title"] == "" and detail["questions"][0]["options"] is None

        listed = (await http.get("exams")).raise_for_status().json()["history"]
        row = next(item for item in listed if item["id"] == exam_id)
        assert row["status"] == Exam.STATUS_CREATED
        assert row["started_at"] is None and row["deadline_at"] is None
        assert row["duration_minutes"] == 10

        # Cannot save answers, submit, or auto_timeout-submit before starting.
        save_before = await http.post(
            f"exams/{exam_id}/answers",
            json={"order_no": 1, "choice_index": 0, "expected_revision": 0},
        )
        assert save_before.status_code == 409
        submit_before = await http.post(f"exams/{exam_id}/submit", json={"answers": []})
        assert submit_before.status_code == 409
        auto_timeout_before = await http.post(
            f"exams/{exam_id}/submit",
            json={"answers": [], "auto_timeout": True},
        )
        assert auto_timeout_before.status_code == 409
        assert "尚未开始" in auto_timeout_before.text

        # Concurrent explicit starts under Workspace -> Exam lock yield one started_at and one event.
        r1, r2 = await asyncio.gather(
            http.post(f"exams/{exam_id}/start"),
            http.post(f"exams/{exam_id}/start"),
        )
        started = r1.raise_for_status().json()
        started_concurrent = r2.raise_for_status().json()
        assert started["status"] == Exam.STATUS_ACTIVE
        assert started["started_at"] is not None and started["started_at"] == started_concurrent["started_at"]
        assert started["deadline_at"] is not None and started["deadline_at"] == started_concurrent["deadline_at"]
        assert started["questions"][0]["title"] == q.title
        assert started["questions"][0]["options"] == q.options
        assert started["questions"][0]["short_code"] == q.short_code
        delta = datetime.fromisoformat(started["deadline_at"]) - datetime.fromisoformat(started["started_at"])
        assert delta == timedelta(minutes=12)  # 10m + 2m non-interview_agent grace

        # Chat tool get_exam_res also withholds stem/reference_answer while ACTIVE.
        res_active = await get_exam_res(db_session, SimpleNamespace(workspace_id=test_workspace.id), f"{exam_id}:1")
        assert res_active is not None and res_active["status"] == Exam.STATUS_ACTIVE
        assert "question" not in res_active and "restricted_reason" in res_active

        # Calling /start again while ACTIVE is idempotent and NEVER resets started_at.
        await asyncio.sleep(0.05)
        started_again = (await http.post(f"exams/{exam_id}/start")).raise_for_status().json()
        assert started_again["status"] == Exam.STATUS_ACTIVE
        assert started_again["started_at"] == started["started_at"]
        assert started_again["deadline_at"] == started["deadline_at"]

        # exam.started event was recorded once.
        started_events = (
            await db_session.scalars(
                select(Event).where(
                    Event.workspace_id == test_workspace.id,
                    Event.kind == "exam.started",
                    Event.payload["exam_id"].as_integer() == exam_id,
                )
            )
        ).all()
        assert len(started_events) == 1

        # Saving answers and submitting now succeed cleanly.
        saved = (
            await http.post(
                f"exams/{exam_id}/answers",
                json={"order_no": 1, "choice_index": 0, "expected_revision": 0},
            )
        ).raise_for_status().json()
        assert saved["revision"] == 1
        submitted = await http.post(f"exams/{exam_id}/submit", json={"answers": []})
        assert submitted.status_code == 202

        # Cannot call /start after submission.
        start_after_submit = await http.post(f"exams/{exam_id}/start")
        assert start_after_submit.status_code == 409


@pytest.mark.asyncio
async def test_abort_created_exam_and_block_start_on_aborted_or_voice_mock(
    db_session, test_workspace, factory,
):
    _skill, q = await _seed_mcq(db_session, test_workspace)
    async with _client(test_workspace) as http:
        created = (
            await http.post(
                "exams",
                json={"kind": "bank_exam", "question_count": 1, "duration_minutes": 15, "question_ids": [q.id]},
            )
        ).raise_for_status().json()
        exam_id = created["id"]
        aborted = (await http.post(f"exams/{exam_id}/abort")).raise_for_status().json()
        assert aborted["status"] == Exam.STATUS_ABORTED
        assert (await http.post(f"exams/{exam_id}/start")).status_code == 409

    voice = Exam(
        workspace_id=test_workspace.id,
        title="口述模拟",
        kind=Exam.KIND_VOICE_MOCK,
        status=Exam.STATUS_ACTIVE,
        duration_minutes=15,
    )
    expired_exam = Exam(
        workspace_id=test_workspace.id,
        title="已过期试卷",
        kind=Exam.KIND_BANK,
        status=Exam.STATUS_EXPIRED,
        duration_minutes=15,
    )
    completed_exam = Exam(
        workspace_id=test_workspace.id,
        title="已完成试卷",
        kind=Exam.KIND_BANK,
        status=Exam.STATUS_COMPLETED,
        duration_minutes=15,
    )
    code_q = Question(
        workspace_id=test_workspace.id,
        short_code="STC-" + uuid4().hex[:8],
        title="实现滑动窗口限流器",
        topic="code",
        qtype="code",
        difficulty=3,
        generation_meta={"starter_code": "def allow():\n    pass\n", "answer_format": "code"},
        rubric={"max_points": 5, "points": [{"title": "Sliding window"}]},
    )
    db_session.add_all([voice, expired_exam, completed_exam, code_q])
    await db_session.commit()
    async with _client(test_workspace) as http:
        assert (await http.post(f"exams/{voice.id}/start")).status_code == 409
        assert (await http.post(f"exams/{expired_exam.id}/start")).status_code == 409
        assert (await http.post(f"exams/{completed_exam.id}/start")).status_code == 409
        code_exam = (
            await http.post(
                "exams",
                json={"kind": "bank_exam", "question_count": 1, "duration_minutes": 15, "question_ids": [code_q.id]},
            )
        ).raise_for_status().json()
        run_code_res = await http.post(
            f"exams/{code_exam['id']}/questions/1/run-code",
            json={"language": "python", "code": "print(1)"},
        )
        assert run_code_res.status_code == 409


@pytest.mark.asyncio
async def test_create_exam_wf_and_note_mastery_loop_treat_created_as_unstarted_in_progress(
    db_session, test_workspace, factory,
):
    skill, q = await _seed_mcq(db_session, test_workspace)
    note = StudyNote(
        workspace_id=test_workspace.id,
        title="第 1 讲：KV Cache 机制",
        kind="curriculum",
        domain_id=skill.key,
    )
    db_session.add(note)
    await db_session.commit()

    # Chat Agent workflow creates paper in CREATED without starting the clock.
    wf_res = await create_exam_wf(
        db_session,
        SimpleNamespace(workspace_id=test_workspace.id),
        {"kind": Exam.KIND_FOCUSED, "question_count": 1, "duration_minutes": 20, "skill_key": skill.key},
    )
    await db_session.commit()
    assert wf_res["status"] == Exam.STATUS_CREATED
    wf_exam = await db_session.get(Exam, wf_res["exam_id"])
    assert wf_exam is not None and wf_exam.started_at is None

    # Note-bound pre-test created in CREATED appears in mastery loop active_exam immediately.
    note_exam = Exam(
        workspace_id=test_workspace.id,
        title="学前测 · KV Cache 机制",
        kind=Exam.KIND_BANK,
        status=Exam.STATUS_CREATED,
        duration_minutes=25,
        started_at=None,
        source_note_id=note.id,
        exam_phase="pre",
    )
    db_session.add(note_exam)
    await db_session.commit()

    summary = await build_note_mastery_loop_summary(db_session, test_workspace.id, note.id)
    assert summary["active_exam"] is not None
    assert summary["active_exam"]["exam_id"] == note_exam.id
    assert summary["active_exam"]["status"] == Exam.STATUS_CREATED
    assert summary["active_exam"]["started_at"] is None
    assert summary["recommended_action"] == "resume_exam"


@pytest.mark.asyncio
async def test_live_exam_background_task_persists_created_exam_with_paused_timer(
    db_session, test_workspace, factory, monkeypatch,
):
    from app import db as app_db
    from app.ai.llm.adapter import LLMCallResult
    from app.domains.assessment import live_tasks
    from app.domains.assessment.live_tasks import batch_stream, persistence, runner, state

    monkeypatch.setattr(app_db, "SessionLocal", factory)
    skill, _q = await _seed_mcq(db_session, test_workspace)

    fake_cfg = {
        "provider": "openai",
        "base_url": "https://api.example.com/v1",
        "model": "gpt-4o-mini",
        "api_key": "sk-test",
        "source": "db",
    }
    raw_paper = json.dumps(
        {
            "questions": [
                {
                    "format": "single_choice",
                    "title": "关于 KV Cache 显存占用的说法哪项正确？",
                    "difficulty": 3,
                    "options": ["与序列长度和层数线性相关", "与 batch size 无关", "仅存在于训练阶段", "无需显存"],
                    "answer_index": 0,
                    "rubric_points": [{"title": "KV Cache 线性增长", "keywords": ["序列长度"]}],
                    "reference_answer": "KV Cache 随序列长度线性增长。",
                }
            ]
        },
        ensure_ascii=False,
    )

    async def fake_resolve_cfg(_ws_id):
        return fake_cfg

    async def fake_complete(_messages, **_kwargs):
        return LLMCallResult(ok=True, content=raw_paper, usage={"prompt_tokens": 80, "completion_tokens": 120})

    for mod in (state, runner, batch_stream, persistence, live_tasks):
        if hasattr(mod, "resolve_live_exam_llm_config"):
            monkeypatch.setattr(mod, "resolve_live_exam_llm_config", fake_resolve_cfg)
    monkeypatch.setattr(batch_stream.llm_adapter, "complete", fake_complete)

    async with _client(test_workspace) as http:
        resp = await http.post(
            "tasks/live-exam",
            json={
                "question_count": 1,
                "duration_minutes": 15,
                "idempotency_key": f"live-paused-{uuid4().hex}",
                "interview_agent": {
                    "mode": "test",
                    "source": "ai_live",
                    "topic": "KV Cache",
                    "skill_key": skill.key,
                    "question_mix": {"single_choice": 1},
                },
            },
        )
        assert resp.status_code == 202, resp.text
        task_id = resp.json()["id"]

        for _ in range(80):
            detail = (await http.get(f"tasks/{task_id}")).raise_for_status().json()
            if detail["status"] in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(0.05)

        assert detail["status"] == "completed", detail
        done_logs = " ".join(item["text"] for item in detail["thinking_log"])
        assert "点击开始考试后才开始计时" in done_logs
        assert "已开始计时" not in done_logs

        exam_id = detail["result_exam_id"]
        exam_detail = (await http.get(f"exams/{exam_id}")).raise_for_status().json()
        assert exam_detail["status"] == Exam.STATUS_CREATED
        assert exam_detail["started_at"] is None
        assert exam_detail["deadline_at"] is None

        started = (await http.post(f"exams/{exam_id}/start")).raise_for_status().json()
        assert started["status"] == Exam.STATUS_ACTIVE
        assert started["started_at"] is not None
        assert started["deadline_at"] is not None
