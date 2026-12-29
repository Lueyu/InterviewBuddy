"""W3 Backend Tests: 6-format exam engine, multi/fill/spot_bug scoring, and AI Live Exam."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import exams
from app.config import get_settings
from app.main import app
from app.models import Evidence, Question, Skill, SkillState, StudySession
from app.domains.assessment import jobs
from app.domains.assessment import worker
from app.domains.assessment import exams as interview_exam
from app.domains.assessment.grading.scorer import score_fill_blank, score_multi_choice, score_spot_bug
from app.ai.llm.structured_output import StructuredCallResult


@pytest.fixture
def factory(db_session, monkeypatch):
    maker = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def session_dependency():
        async with maker() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, exams.get_session, session_dependency)
    return maker


def client(workspace):
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test/api/v1/",
        headers={
            "X-Api-Token": get_settings().api_token,
            "X-Workspace": workspace.slug,
            "Accept-Language": "zh-CN",
        },
    )


def test_multi_choice_fill_blank_and_spot_bug_deterministic_scoring():
    mc = SimpleNamespace(
        qtype="multi_choice",
        options=["Keep prefix stable", "Inject timestamp", "Mask old tool outputs", "Shuffle tools"],
        rubric={"answer_indices": [0, 2], "max_points": 5.0},
    )
    assert score_multi_choice(mc, [0, 2])["verdict"] == "CORRECT"
    assert score_multi_choice(mc, [0, 2])["points"] == 5.0
    partial = score_multi_choice(mc, [0])
    assert partial["verdict"] == "PARTIAL" and partial["points"] == 2.5
    wrong = score_multi_choice(mc, [0, 1])
    assert wrong["verdict"] == "WRONG" and wrong["points"] == 0.0

    fb = SimpleNamespace(
        qtype="fill_blank",
        title="Mark timeout as {{blank_0}} and block {{blank_1}}.",
        rubric={
            "max_points": 5.0,
            "blanks": [
                {"index": 0, "label": "状态", "accepted_keywords": ["UNCERTAIN"]},
                {"index": 1, "label": "动作", "accepted_keywords": ["自动重发", "auto-retry"]},
            ],
        },
    )
    fb_full = score_fill_blank(fb, [" uncertain ", "阻断自动重发"])
    assert fb_full["verdict"] == "CORRECT" and fb_full["points"] == 5.0
    fb_part = score_fill_blank(fb, ["UNCERTAIN", "other"])
    assert fb_part["verdict"] == "PARTIAL" and fb_part["points"] == 2.5 and fb_part["unmatched_indices"] == [1]
    fb_sem = score_fill_blank(fb, ["UNCERTAIN", "prevent duplicate dispatch"], semantic_matches={1})
    assert fb_sem["verdict"] == "CORRECT" and fb_sem["points"] == 5.0

    sb = SimpleNamespace(
        qtype="spot_bug",
        options=["Missing lock", "Race on shared state", "Memory leak", "Deadlock"],
        rubric={
            "answer_index": 1,
            "max_points": 5.0,
            "points": [{"title": "Explain CAS/lock guard", "keywords": ["cas", "乐观锁"]}],
        },
    )
    assert score_spot_bug(sb, choice_index=0, text="cas")["verdict"] == "WRONG"
    assert score_spot_bug(sb, choice_index=1, text="")["verdict"] == "PARTIAL"
    assert score_spot_bug(sb, choice_index=1, text="需要乐观锁 CAS 校验")["verdict"] == "CORRECT"


@pytest.mark.asyncio
async def test_ai_live_unconfigured_fails_honestly_without_substituting_bank(db_session, test_workspace, factory, monkeypatch):
    async def fake_effective():
        return {"provider": "", "base_url": "", "model": "", "api_key": "", "source": "none"}

    monkeypatch.setattr(interview_exam.llm_adapter, "_effective", fake_effective)
    before_q = await db_session.scalar(select(func.count()).select_from(Question))

    async with client(test_workspace) as http:
        resp = await http.post(
            "exams",
            json={
                "kind": "bank_exam",
                "idempotency_key": uuid4().hex,
                "question_count": 2,
                "duration_minutes": 20,
                "interview_agent": {
                    "mode": "test",
                    "source": "ai_live",
                    "topic": "Agent 状态机",
                    "question_mix": {"single_choice": 1, "multi_choice": 1},
                },
            },
        )
        assert resp.status_code == 503
        detail = resp.json()["detail"]
        assert detail["code"] == "AI_LIVE_LLM_UNCONFIGURED"

    after_q = await db_session.scalar(select(func.count()).select_from(Question))
    assert after_q == before_q


@pytest.mark.asyncio
async def test_ai_live_invalid_schema_blocks_persistence(db_session, test_workspace, factory, monkeypatch):
    async def fake_effective():
        return {"provider": "openai", "base_url": "https://api.example.com/v1", "model": "gpt-4o", "api_key": "sk-test", "source": "db"}

    bad_paper = interview_exam.LiveExamPaperSchema(
        questions=[
            interview_exam.LiveExamQuestionSchema(
                format="fill_blank",
                title="Missing placeholder completely",
                difficulty=3,
                blanks=[interview_exam.LiveBlankSpec(label="slot", accepted_keywords=["KV"])],
                rubric_points=[interview_exam.LiveRubricPoint(title="KV Cache", keywords=["KV"])],
                reference_answer="KV Cache",
            )
        ]
    )

    async def fake_structured(*args, **kwargs):
        return StructuredCallResult(ok=True, parsed=bad_paper, calls=1)

    monkeypatch.setattr(interview_exam.llm_adapter, "_effective", fake_effective)
    monkeypatch.setattr(interview_exam.llm_adapter, "complete_structured", fake_structured)
    before_q = await db_session.scalar(select(func.count()).select_from(Question))

    async with client(test_workspace) as http:
        resp = await http.post(
            "exams",
            json={
                "kind": "bank_exam",
                "idempotency_key": uuid4().hex,
                "question_count": 1,
                "duration_minutes": 15,
                "interview_agent": {
                    "mode": "test",
                    "source": "ai_live",
                    "topic": "KV Cache",
                    "question_mix": {"fill_blank": 1},
                },
            },
        )
        assert resp.status_code == 502
        assert resp.json()["detail"]["code"] == "AI_LIVE_GENERATION_INVALID"

    after_q = await db_session.scalar(select(func.count()).select_from(Question))
    assert after_q == before_q


@pytest.mark.asyncio
async def test_ai_live_formal_exam_full_lifecycle_scores_and_updates_competency(db_session, test_workspace, factory, monkeypatch):
    study = StudySession(workspace_id=test_workspace.id, title="AI Live Study")
    skill = Skill(key="agent_reliability_" + uuid4().hex[:6], name="Agent Reliability")
    db_session.add_all([study, skill])
    await db_session.commit()

    async def fake_effective():
        return {"provider": "openai", "base_url": "https://api.example.com/v1", "model": "gpt-4o", "api_key": "sk-test", "source": "db"}

    good_paper = interview_exam.LiveExamPaperSchema(
        questions=[
            interview_exam.LiveExamQuestionSchema(
                format="single_choice",
                title="Which state prevents duplicate external tool dispatch on timeout?",
                difficulty=4,
                options=["RETRY_NOW", "UNCERTAIN", "SKIPPED", "DONE"],
                answer_index=1,
                rubric_points=[interview_exam.LiveRubricPoint(title="UNCERTAIN blocks auto-retry", keywords=["UNCERTAIN"])],
                reference_answer="UNCERTAIN freezes automatic retries until reconciled.",
            ),
            interview_exam.LiveExamQuestionSchema(
                format="multi_choice",
                title="Which practices preserve KV Prefix Cache hit rates?",
                difficulty=4,
                options=["Keep static system prompt prefix", "Insert live timestamp in line 1", "Mask old tool outputs without reordering", "Randomize tools"],
                answer_indices=[0, 2],
                rubric_points=[interview_exam.LiveRubricPoint(title="Prefix stability", keywords=["prefix"])],
                reference_answer="Options A and C preserve byte-level prefix stability.",
            ),
            interview_exam.LiveExamQuestionSchema(
                format="fill_blank",
                title="On timeout mark state as {{blank_0}} and guard concurrent writes with {{blank_1}}.",
                difficulty=4,
                blanks=[
                    interview_exam.LiveBlankSpec(label="状态", accepted_keywords=["UNCERTAIN"]),
                    interview_exam.LiveBlankSpec(label="并发控制", accepted_keywords=["CAS", "乐观锁"]),
                ],
                rubric_points=[interview_exam.LiveRubricPoint(title="State and CAS", keywords=["UNCERTAIN", "CAS"])],
                reference_answer="UNCERTAIN + CAS.",
            ),
            interview_exam.LiveExamQuestionSchema(
                format="spot_bug",
                title="Identify the production defect in the worker lease loop.",
                code_snippet="if not lock_held:\n    dispatch_payment()\n    save_intent()",
                difficulty=4,
                options=["Intent persisted after irreversible side effect", "Unused import", "Wrong indentation", "Missing docstring"],
                answer_index=0,
                rubric_points=[interview_exam.LiveRubricPoint(title="Persist intent before side effect", keywords=["intent", "幂等"])],
                reference_answer="Intent must be persisted before calling dispatch_payment.",
            ),
        ]
    )

    async def fake_structured(*args, **kwargs):
        return StructuredCallResult(ok=True, parsed=good_paper, calls=1)

    monkeypatch.setattr(interview_exam.llm_adapter, "_effective", fake_effective)
    monkeypatch.setattr(interview_exam.llm_adapter, "complete_structured", fake_structured)

    async with client(test_workspace) as http:
        created = (
            await http.post(
                "exams",
                json={
                    "kind": "bank_exam",
                    "idempotency_key": uuid4().hex,
                    "question_count": 4,
                    "duration_minutes": 25,
                    "interview_agent": {
                        "mode": "test",
                        "source": "ai_live",
                        "origin_session_id": study.id,
                        "topic": skill.key,
                        "question_mix": {
                            "single_choice": 1,
                            "multi_choice": 1,
                            "fill_blank": 1,
                            "spot_bug": 1,
                        },
                    },
                },
            )
        ).raise_for_status().json()

        exam_id = created["id"]
        assert created["source"] == "ai_live"
        assert len(created["questions"]) == 4
        assert [q["answer_format"] for q in created["questions"]] == [
            "single_choice",
            "multi_choice",
            "fill_blank",
            "spot_bug",
        ]
        assert created["questions"][0]["ai_live"] is True
        assert created["questions"][2]["blanks_count"] == 2
        assert created["questions"][3]["code_snippet"] is None

        started = (await http.post(f"exams/{exam_id}/start")).raise_for_status().json()
        assert "dispatch_payment" in (started["questions"][3]["code_snippet"] or "")

        # Out-of-range multi_choice rejected cleanly
        bad_save = await http.post(
            f"exams/{exam_id}/answers",
            json={"order_no": 2, "structured_answer": {"choice_indices": [99]}, "expected_revision": 0},
        )
        assert bad_save.status_code == 422

        # Save answers across all 4 formats
        (await http.post(f"exams/{exam_id}/answers", json={"order_no": 1, "choice_index": 1, "expected_revision": 0})).raise_for_status()
        (await http.post(f"exams/{exam_id}/answers", json={"order_no": 2, "structured_answer": {"choice_indices": [0]}, "expected_revision": 0})).raise_for_status()
        (await http.post(f"exams/{exam_id}/answers", json={"order_no": 3, "structured_answer": {"blanks": ["UNCERTAIN", "CAS"]}, "expected_revision": 0})).raise_for_status()
        (await http.post(f"exams/{exam_id}/answers", json={"order_no": 4, "structured_answer": {"choice_index": 0, "reason": "必须先写 intent 保证幂等"}, "expected_revision": 0})).raise_for_status()

        queued = (await http.post(f"exams/{exam_id}/submit", json={"answers": []})).raise_for_status().json()
        for _ in range(4):
            claim = await jobs.claim_step(db_session, "w3-worker")
            assert claim is not None and claim.run_id == queued["task_id"]
            await jobs.complete_step(db_session, claim, await worker.evaluate(claim, {}))
        await worker.reconcile(factory)

        report = (await http.get(f"exams/{exam_id}/report")).raise_for_status().json()
        assert report["status"] == "COMPLETED"
        # Q1=5, Q2=2.5 (partial multi_choice), Q3=5, Q4=5 -> 17.5/20 = 87.5
        assert report["score"] == 87.5
        verdicts = [q["answer"]["verdict"] for q in report["questions"]]
        assert verdicts == ["CORRECT", "PARTIAL", "CORRECT", "CORRECT"]
        assert report["questions"][0]["provenance"]["source"] == "ai_live"
        assert report["questions"][0]["provenance"]["ai_live"] is True
        assert report["questions"][1]["correct_choice_indices"] == [0, 2]
        assert len(report["questions"][2]["correct_blanks"]) == 2

        # Formal AI Live exam writes Evidence and updates SkillState
        ev_count = await db_session.scalar(
            select(func.count()).select_from(Evidence).where(Evidence.workspace_id == test_workspace.id)
        )
        assert ev_count == 4
        st = await db_session.scalar(
            select(SkillState).where(SkillState.workspace_id == test_workspace.id, SkillState.skill_id == skill.id)
        )
        assert st is not None
        assert st.evidence_coverage == 4


@pytest.mark.asyncio
async def test_w3_security_and_scoring_review_regressions(db_session, test_workspace, factory, monkeypatch, tmp_path):
    import json
    from app.ai.eval.rubric_contract import AssessmentJudgeError
    from app.domains.assessment.versions import fill_blank_rubric, spot_bug_rubric

    # 1. Non-contiguous blank placeholder indices rejected
    with pytest.raises(AssessmentJudgeError):
        fill_blank_rubric(
            {"blanks": [{"index": 0, "accepted_keywords": ["CAS"]}]},
            "Only {{blank_1}} appears",
        )

    # 2. spot_bug rejects bool answer_index and never awards full credit for blank reason
    with pytest.raises(AssessmentJudgeError):
        spot_bug_rubric({"answer_index": True, "keywords": ["cas"]}, ["A", "B"])
    sb_no_kw = SimpleNamespace(
        qtype="spot_bug",
        options=["A", "B"],
        rubric={"answer_index": 1, "max_points": 5.0, "keywords": ["cas"]},
    )
    blank_reason = score_spot_bug(sb_no_kw, choice_index=1, text="   ")
    assert blank_reason["verdict"] == "PARTIAL"
    assert blank_reason["points"] == 3.0
    matched_reason = score_spot_bug(sb_no_kw, choice_index=1, text="use cas guard")
    assert matched_reason["verdict"] == "CORRECT"

    # 3. AI live HTML-escapes reference_answer and degraded report redacts reference/rubric
    async def fake_effective():
        return {"provider": "openai", "base_url": "https://api.example.com/v1", "model": "gpt-4o", "api_key": "sk-test", "source": "db"}

    xss_paper = interview_exam.LiveExamPaperSchema(
        questions=[
            interview_exam.LiveExamQuestionSchema(
                format="fill_blank",
                title="Status is {{blank_0}}.",
                difficulty=3,
                blanks=[interview_exam.LiveBlankSpec(label="status", accepted_keywords=["UNCERTAIN"])],
                rubric_points=[interview_exam.LiveRubricPoint(title="Status", keywords=["UNCERTAIN"])],
                reference_answer="<script>alert(1)</script>\nSafe line",
            ),
        ]
    )

    async def fake_call_structured(*args, **kwargs):
        return StructuredCallResult(ok=True, parsed=xss_paper, calls=1)

    monkeypatch.setattr(interview_exam.llm_adapter, "_effective", fake_effective)
    monkeypatch.setattr(interview_exam.llm_adapter, "complete_structured", fake_call_structured)

    async with client(test_workspace) as http:
        created = (
            await http.post(
                "exams",
                json={
                    "kind": "bank_exam",
                    "idempotency_key": uuid4().hex,
                    "question_count": 1,
                    "duration_minutes": 10,
                    "interview_agent": {
                        "mode": "practice",
                        "source": "ai_live",
                        "topic": "XSS & Redaction",
                        "question_mix": {"fill_blank": 1},
                    },
                },
            )
        ).raise_for_status().json()
        exam_id = created["id"]
        started_xss = (await http.post(f"exams/{exam_id}/start")).raise_for_status().json()

        # Verify persisted Question.answer_html is HTML-escaped
        q_row = await db_session.scalar(
            select(Question).where(Question.short_code == started_xss["questions"][0]["short_code"])
        )
        assert q_row is not None
        assert "<script>" not in (q_row.answer_html or "")
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in (q_row.answer_html or "")

        # Verify fill_blank semantic match replay via cached_result preserves semantic credit
        (await http.post(
            f"exams/{exam_id}/answers",
            json={"order_no": 1, "structured_answer": {"blanks": ["indeterminate state"]}, "expected_revision": 0},
        )).raise_for_status()
        queued = (await http.post(f"exams/{exam_id}/submit", json={"answers": []})).raise_for_status().json()

        async def fake_semantic(_claim, _cfg, _payload, _blanks, unmatched):
            return set(unmatched), {"total_tokens": 25}

        monkeypatch.setattr(worker, "_semantic_fill_blank_matches", fake_semantic)
        claim = await jobs.claim_step(db_session, "w3-worker-sem")
        assert claim is not None and claim.run_id == queued["task_id"]
        result = await worker.evaluate(claim, {})
        assert result["verdict"] == "CORRECT"
        assert result["judge_version"] == "rule-semantic-v2"
        assert result["semantic_matches"] == [0]
        # Replay cached_result via local outbox file without re-running semantic judge
        outbox_file = tmp_path / "sem_outbox.json"
        outbox_file.write_text(
            json.dumps(
                {
                    "run_id": claim.run_id,
                    "step_id": claim.step_id,
                    "input_hash": claim.input_hash,
                    "generation": claim.generation,
                    "result": result,
                }
            ),
            encoding="utf-8",
        )
        replayed = worker.cached_result(outbox_file, claim)
        assert replayed is not None
        assert replayed["verdict"] == "CORRECT"
        assert replayed["points"] == 5.0
        assert replayed["judge_version"] == "rule-semantic-v2"

        # Simulate terminal failure (degraded exam) and verify _exam_report redacts reference_answer and frozen.rubric/answer_html
        await jobs.fail_step(db_session, claim, AssessmentJudgeError("NOT_CONFIGURED", "degraded"))
        await worker.reconcile(factory)
        degraded_report = (await http.get(f"exams/{exam_id}/report")).raise_for_status().json()
        q0 = degraded_report["questions"][0]
        assert q0["reference_answer"] is None
        assert "rubric" not in (q0.get("frozen") or {})
        assert "answer_html" not in (q0.get("frozen") or {})


        # Verify completed rule-semantic-v2 formal exam writes OBSERVED_UNCALIBRATED and passes assessed_observations
        sem_exam = (
            await http.post(
                "exams",
                json={
                    "kind": "bank_exam",
                    "idempotency_key": uuid4().hex,
                    "question_count": 1,
                    "duration_minutes": 10,
                    "interview_agent": {
                        "mode": "test",
                        "source": "ai_live",
                        "topic": "Semantic Fill Blank Evidence",
                        "question_mix": {"fill_blank": 1},
                    },
                },
            )
        ).raise_for_status().json()
        sem_exam_id = sem_exam["id"]
        (await http.post(f"exams/{sem_exam_id}/start")).raise_for_status()
        (await http.post(
            f"exams/{sem_exam_id}/answers",
            json={"order_no": 1, "structured_answer": {"blanks": ["indeterminate state"]}, "expected_revision": 0},
        )).raise_for_status()
        sem_queued = (await http.post(f"exams/{sem_exam_id}/submit", json={"answers": []})).raise_for_status().json()
        sem_claim = await jobs.claim_step(db_session, "w3-worker-sem-formal")
        assert sem_claim is not None and sem_claim.run_id == sem_queued["task_id"]
        sem_res = await worker.evaluate(sem_claim, {})
        assert sem_res["judge_version"] == "rule-semantic-v2"
        await jobs.complete_step(db_session, sem_claim, sem_res)
        await worker.reconcile(factory)
        from app.domains.assessment.competency import assessed_observations
        sem_ev = await db_session.scalar(
            select(Evidence).where(
                Evidence.workspace_id == test_workspace.id,
                Evidence.source_ref == f"exam:{sem_exam_id}#q1",
            )
        )
        assert sem_ev is not None
        assert sem_ev.grade == "OBSERVED_UNCALIBRATED"
        assert sem_ev.support == 0.0
        assert len(assessed_observations([sem_ev])) == 1


pytestmark = pytest.mark.usefixtures("enrolled_default_owner")
