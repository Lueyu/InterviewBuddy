"""Regression tests for automatic exam grading on deadline expiration and legacy EXPIRED recovery."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import exams
from app.config import get_settings
from app.domains.assessment import jobs, worker
from app.domains.assessment.expiration import sweep_expired_exams
from app.main import app
from app.models import Evidence, Exam, LearningTask, Question, ScoringRun, Skill, SkillState

pytestmark = pytest.mark.usefixtures("enrolled_default_owner")


@pytest.fixture
def factory(db_session, monkeypatch):
    maker = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def session_dependency():
        async with maker() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, exams.get_session, session_dependency)
    return maker


def _client(ws):
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test/api/v1",
        headers={"X-Api-Token": get_settings().api_token, "X-Workspace": ws.slug},
    )


async def _seed_paper_questions(db_session, ws):
    skill = Skill(key="exp-" + uuid4().hex[:8], name="Context Engineering")
    db_session.add(skill)
    await db_session.flush()
    q_multi = Question(
        workspace_id=ws.id,
        short_code="EXP-MC-" + uuid4().hex[:6],
        title="Select KV-Cache safe practices",
        qtype="multi_choice",
        topic=skill.key,
        skill=skill,
        difficulty=3,
        options=["Keep static system prompt first", "Inject current timestamp at prefix", "Append dynamic notes at tail"],
        answer_html="A and C",
        rubric={"max_points": 5, "answer_indices": [0, 2]},
    )
    q_open_1 = Question(
        workspace_id=ws.id,
        short_code="EXP-OP1-" + uuid4().hex[:6],
        title="Explain Prefix KV-Cache invalidation diagnosis",
        qtype="open",
        topic=skill.key,
        skill=skill,
        difficulty=3,
        answer_html="Keep system prompt and tool schemas byte-identical across turns.",
        rubric={"max_points": 5, "points": [{"title": "Prefix stability across turns"}]},
    )
    q_open_2 = Question(
        workspace_id=ws.id,
        short_code="EXP-OP2-" + uuid4().hex[:6],
        title="Explain multi-vendor cache billing break-even",
        qtype="open",
        topic=skill.key,
        skill=skill,
        difficulty=3,
        answer_html="Compare cache write overhead against read discount over expected turn count.",
        rubric={"max_points": 5, "points": [{"title": "Break-even turn calculation"}]},
    )
    db_session.add_all([q_multi, q_open_1, q_open_2])
    await db_session.commit()
    return skill, [q_multi, q_open_1, q_open_2]


async def _create_exam(http, question_ids, duration_minutes=15):
    resp = await http.post(
        "/exams",
        json={
            "kind": "bank_exam",
            "question_count": len(question_ids),
            "duration_minutes": duration_minutes,
            "question_ids": question_ids,
        },
    )
    resp.raise_for_status()
    created = resp.json()
    started = await http.post(f"/exams/{created['id']}/start")
    started.raise_for_status()
    return started.json()


@pytest.mark.asyncio
async def test_overdue_answered_exam_auto_submits_on_detail_and_grades_partial_answers(
    db_session, test_workspace, factory, monkeypatch,
):
    skill, qs = await _seed_paper_questions(db_session, test_workspace)
    try:
        async with _client(test_workspace) as http:
            created = await _create_exam(http, [q.id for q in qs], duration_minutes=15)
            exam_id = created["id"]
            # Answer Q1 (multi_choice) and Q2 (open); leave Q3 blank (same shape as production Exam 35).
            (await http.post(
                f"/exams/{exam_id}/answers",
                json={"order_no": 1, "structured_answer": {"choice_indices": [0, 2]}, "expected_revision": 0},
            )).raise_for_status()
            (await http.post(
                f"/exams/{exam_id}/answers",
                json={"order_no": 2, "text_answer": "Keep system prompt and tools byte-identical.", "expected_revision": 0},
            )).raise_for_status()

            # Expire exam past its 15+2=17m deadline
            old_start = datetime.now(timezone.utc) - timedelta(minutes=20)
            await db_session.execute(update(Exam).where(Exam.id == exam_id).values(started_at=old_start))
            await db_session.commit()

            # List projection shows SCORING without mutating rows
            listed = (await http.get("/exams")).raise_for_status().json()
            row = next(item for item in listed["history"] if item["id"] == exam_id)
            assert row["status"] == "SCORING"

            # Opening exam detail auto-submits into SCORING instead of EXPIRED
            detail = (await http.get(f"/exams/{exam_id}")).raise_for_status().json()
            assert detail["status"] == "SCORING"

            exam_row = await db_session.get(Exam, exam_id)
            await db_session.refresh(exam_row)
            assert exam_row.active_scoring_run_id is not None
            assert exam_row.submitted_at == old_start + timedelta(minutes=17)
            run = await db_session.get(ScoringRun, exam_row.active_scoring_run_id)
            assert run.meta.get("auto_submitted_on_timeout") is True

            # Report endpoint immediately returns SCORING state
            report_pending = (await http.get(f"/exams/{exam_id}/report")).raise_for_status().json()
            assert report_pending["status"] == "SCORING"
            assert report_pending["scoring_task"]["total_count"] == 3

            # Fake open-question LLM evaluator so worker can grade all 3 steps cleanly
            orig_eval = worker.evaluate

            async def _fake_eval(claim, cfg, repair=None, **kwargs):
                if claim.payload["qtype"] == "open" and (claim.payload["submitted_answer"].get("text_answer") or "").strip():
                    rubric = claim.payload["rubric"]
                    c = rubric["criteria"][0]
                    return {
                        "verdict": "CORRECT",
                        "points": float(rubric.get("max_points", 5)),
                        "max_points": float(rubric.get("max_points", 5)),
                        "overall_score": 100.0,
                        "hit": [c["title"]],
                        "missing": [],
                        "reasoning": "Covers prefix stability.",
                        "criterion_scores": [{
                            "criterion_id": c["criterion_id"],
                            "title": c["title"],
                            "score": 4,
                            "max_score": 4,
                            "answer_quotes": ["Keep system prompt"],
                            "satisfied_anchors": [c["score_anchors"][-1]["anchor_id"]],
                            "missing_points": [],
                            "reasoning_summary": "Accurate.",
                            "why_not_higher": "Full marks.",
                        }],
                        "question_id": claim.payload["question_id"],
                        "answer_revision_id": claim.payload["answer_revision_id"],
                        "rubric_version": rubric["rubric_version"],
                        "judge_version": "judge-v2",
                        "validation_status": "VALID",
                        "confidence_status": "MODEL_JUDGED",
                        "calibration_status": "UNASSESSED",
                        "needs_human_review": False,
                        "usage": {"model_calls": 1},
                        "request_meta": {"request_started": True},
                    }
                return await orig_eval(claim, cfg, repair, **kwargs)

            monkeypatch.setattr(worker, "evaluate", _fake_eval)
            monkeypatch.setattr(
                worker,
                "runtime_config",
                lambda _s, _w: _async_tuple(({"provider": "p", "model": "m", "base_url": "http://x", "api_key": "k"}, None, None)),
            )
            # Align run fingerprint with fake cfg so worker executes step 2
            from app.domains.project.runtime_cfg import model_fingerprint
            run.model_fingerprint = model_fingerprint({"provider": "p", "model": "m", "base_url": "http://x", "api_key": "k"})
            await db_session.commit()

            for _ in range(3):
                async with factory() as s:
                    claim = await jobs.claim_step(s, "test-worker")
                assert claim is not None
                await worker.execute_claim(claim, "test-worker", factory)
            await worker.reconcile(factory)

            done = (await http.get(f"/exams/{exam_id}/report")).raise_for_status().json()
            assert done["status"] == "COMPLETED"
            assert done["gained_points"] == 10.0
            assert done["total_points"] == 15.0
            verdicts = {q["order_no"]: q["answer"]["verdict"] for q in done["questions"]}
            assert verdicts == {1: "CORRECT", 2: "CORRECT", 3: "WRONG"}
    finally:
        await db_session.rollback()
        await db_session.execute(delete(LearningTask).where(LearningTask.workspace_id == test_workspace.id))
        await db_session.execute(delete(Evidence).where(Evidence.workspace_id == test_workspace.id))
        await db_session.execute(delete(SkillState).where(SkillState.workspace_id == test_workspace.id))
        await db_session.execute(text("DELETE FROM workspace_skills WHERE skill_id = :sid"), {"sid": skill.id})
        await db_session.execute(delete(Exam).where(Exam.workspace_id == test_workspace.id))
        await db_session.execute(delete(Question).where(Question.id.in_([q.id for q in qs])))
        await db_session.execute(delete(Skill).where(Skill.id == skill.id))
        await db_session.commit()


async def _async_tuple(val):
    return val


@pytest.mark.asyncio
async def test_overdue_report_and_submit_auto_grade_while_rejecting_late_edits(db_session, test_workspace, factory):
    skill, qs = await _seed_paper_questions(db_session, test_workspace)
    try:
        async with _client(test_workspace) as http:
            # Case 1: Direct GET /report triggers auto-submit on overdue answered exam
            ex1 = await _create_exam(http, [qs[0].id], duration_minutes=10)
            (await http.post(
                f"/exams/{ex1['id']}/answers",
                json={"order_no": 1, "structured_answer": {"choice_indices": [0]}, "expected_revision": 0},
            )).raise_for_status()
            await db_session.execute(
                update(Exam).where(Exam.id == ex1["id"]).values(started_at=datetime.now(timezone.utc) - timedelta(minutes=20))
            )
            await db_session.commit()
            rep = (await http.get(f"/exams/{ex1['id']}/report")).raise_for_status().json()
            assert rep["status"] == "SCORING"
            assert rep["scoring_task"]["total_count"] == 1

            # Case 2: Late save_answer rejects new edit with 409, yet locks & auto-submits pre-deadline answer
            ex2 = await _create_exam(http, [qs[1].id], duration_minutes=10)
            (await http.post(
                f"/exams/{ex2['id']}/answers",
                json={"order_no": 1, "text_answer": "On-time answer", "expected_revision": 0},
            )).raise_for_status()
            await db_session.execute(
                update(Exam).where(Exam.id == ex2["id"]).values(started_at=datetime.now(timezone.utc) - timedelta(minutes=20))
            )
            await db_session.commit()
            late_save = await http.post(
                f"/exams/{ex2['id']}/answers",
                json={"order_no": 1, "text_answer": "Late tampered answer", "expected_revision": 1},
            )
            assert late_save.status_code == 409
            detail2 = (await http.get(f"/exams/{ex2['id']}")).raise_for_status().json()
            assert detail2["status"] == "SCORING"
            assert detail2["questions"][0]["answer"]["text_answer"] == "On-time answer"

            # Case 3: Legacy EXPIRED exam with saved answers (production Exam 35 recovery)
            ex3 = await _create_exam(http, [qs[0].id, qs[1].id], duration_minutes=10)
            (await http.post(
                f"/exams/{ex3['id']}/answers",
                json={"order_no": 1, "structured_answer": {"choice_indices": [0, 2]}, "expected_revision": 0},
            )).raise_for_status()
            await db_session.execute(
                update(Exam).where(Exam.id == ex3["id"]).values(
                    status=Exam.STATUS_EXPIRED,
                    started_at=datetime.now(timezone.utc) - timedelta(minutes=30),
                )
            )
            await db_session.commit()
            # Rejects post-expiry edits
            tamper = await http.post(
                f"/exams/{ex3['id']}/submit",
                json={"answers": [{"order_no": 2, "text_answer": "Cheated after expiry", "expected_revision": 0}]},
            )
            assert tamper.status_code == 409
            # Accepts empty submit to grade saved answers
            recovered = await http.post(f"/exams/{ex3['id']}/submit", json={"answers": []})
            assert recovered.status_code == 202
            assert recovered.json()["status"] == "SCORING"
            # Idempotent re-submit returns same task
            again = await http.post(f"/exams/{ex3['id']}/submit", json={"answers": []})
            assert again.status_code == 202
            assert again.json()["task_id"] == recovered.json()["task_id"]
    finally:
        await db_session.rollback()
        await db_session.execute(delete(LearningTask).where(LearningTask.workspace_id == test_workspace.id))
        await db_session.execute(delete(Evidence).where(Evidence.workspace_id == test_workspace.id))
        await db_session.execute(delete(SkillState).where(SkillState.workspace_id == test_workspace.id))
        await db_session.execute(text("DELETE FROM workspace_skills WHERE skill_id = :sid"), {"sid": skill.id})
        await db_session.execute(delete(Exam).where(Exam.workspace_id == test_workspace.id))
        await db_session.execute(delete(Question).where(Question.id.in_([q.id for q in qs])))
        await db_session.execute(delete(Skill).where(Skill.id == skill.id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_worker_sweep_auto_submits_answered_and_expires_blank_overdue_exams(
    db_session, test_workspace, factory,
):
    skill, qs = await _seed_paper_questions(db_session, test_workspace)
    try:
        async with _client(test_workspace) as http:
            answered_ex = await _create_exam(http, [qs[0].id], duration_minutes=10)
            blank_ex = await _create_exam(http, [qs[1].id], duration_minutes=10)
            active_ex = await _create_exam(http, [qs[2].id], duration_minutes=30)

            (await http.post(
                f"/exams/{answered_ex['id']}/answers",
                json={"order_no": 1, "structured_answer": {"choice_indices": [0, 2]}, "expected_revision": 0},
            )).raise_for_status()

            past = datetime.now(timezone.utc) - timedelta(minutes=25)
            await db_session.execute(
                update(Exam).where(Exam.id.in_([answered_ex["id"], blank_ex["id"]])).values(started_at=past)
            )
            await db_session.commit()

            processed = await sweep_expired_exams(factory)
            assert processed >= 2

            async with factory() as verify_s:
                row_ans = await verify_s.get(Exam, answered_ex["id"])
                row_blank = await verify_s.get(Exam, blank_ex["id"])
                row_act = await verify_s.get(Exam, active_ex["id"])
                assert row_ans.status == Exam.STATUS_SCORING
                assert row_ans.active_scoring_run_id is not None
                assert row_blank.status == Exam.STATUS_EXPIRED
                assert row_blank.active_scoring_run_id is None
                assert row_act.status == Exam.STATUS_ACTIVE
    finally:
        await db_session.rollback()
        await db_session.execute(delete(LearningTask).where(LearningTask.workspace_id == test_workspace.id))
        await db_session.execute(delete(Evidence).where(Evidence.workspace_id == test_workspace.id))
        await db_session.execute(delete(SkillState).where(SkillState.workspace_id == test_workspace.id))
        await db_session.execute(text("DELETE FROM workspace_skills WHERE skill_id = :sid"), {"sid": skill.id})
        await db_session.execute(delete(Exam).where(Exam.workspace_id == test_workspace.id))
        await db_session.execute(delete(Question).where(Question.id.in_([q.id for q in qs])))
        await db_session.execute(delete(Skill).where(Skill.id == skill.id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_p1_regressions_aborted_run_poison_sweep_auto_timeout_blank_and_legacy_rubric(
    db_session, test_workspace, factory, monkeypatch,
):
    from sqlalchemy import select

    from app.domains.assessment import expiration as exp_mod
    from app.models import ExamQuestion, ScoringRun, Workspace

    skill, qs = await _seed_paper_questions(db_session, test_workspace)
    try:
        async with _client(test_workspace) as http:
            # 1. P1-#3: auto_timeout=True blank exam with minor client clock skew must NOT enqueue OFFICIAL 0-score
            blank_skew = await _create_exam(http, [qs[1].id], duration_minutes=30)
            skew_resp = await http.post(
                f"/exams/{blank_skew['id']}/submit",
                json={"answers": [], "auto_timeout": True},
            )
            assert skew_resp.status_code == 409
            row_skew = await db_session.get(Exam, blank_skew["id"])
            assert row_skew.active_scoring_run_id is None

            # 2. P1-#4: overdue ACTIVE exam with incompatible legacy schema_version=1 rubric degrades cleanly to EXPIRED on GET
            legacy_ex = await _create_exam(http, [qs[1].id], duration_minutes=10)
            (await http.post(
                f"/exams/{legacy_ex['id']}/answers",
                json={"order_no": 1, "text_answer": "Saved before deadline", "expected_revision": 0},
            )).raise_for_status()
            eq_row = (await db_session.scalars(
                select(ExamQuestion).where(ExamQuestion.exam_id == legacy_ex["id"])
            )).one()
            broken_snap = dict(eq_row.creation_snapshot or {})
            broken_snap["rubric"] = {**(broken_snap.get("rubric") or {}), "schema_version": 1}
            await db_session.execute(
                update(ExamQuestion).where(ExamQuestion.id == eq_row.id).values(creation_snapshot=broken_snap)
            )
            await db_session.execute(
                update(Exam).where(Exam.id == legacy_ex["id"]).values(
                    started_at=datetime.now(timezone.utc) - timedelta(minutes=25),
                )
            )
            await db_session.commit()
            detail_legacy = (await http.get(f"/exams/{legacy_ex['id']}")).raise_for_status().json()
            assert detail_legacy["status"] == "EXPIRED"

            # 2b. P1-#4 savepoint rollback path: when jobs.enqueue raises HTTPException(409) after dirtying ORM state,
            # expire_or_auto_submit rolls back cleanly without MissingGreenlet and GET /exams/{id} returns EXPIRED.
            sp_ex = await _create_exam(http, [qs[0].id], duration_minutes=10)
            (await http.post(
                f"/exams/{sp_ex['id']}/answers",
                json={"order_no": 1, "structured_answer": {"choice_indices": [0, 2]}, "expected_revision": 0},
            )).raise_for_status()
            await db_session.execute(
                update(Exam).where(Exam.id == sp_ex["id"]).values(
                    started_at=datetime.now(timezone.utc) - timedelta(minutes=25),
                )
            )
            await db_session.commit()

            from fastapi import HTTPException as _HTTPException

            async def _fail_enqueue(*_args, **_kwargs):
                raise _HTTPException(409, "simulated enqueue conflict")

            monkeypatch.setattr(exp_mod.jobs, "enqueue", _fail_enqueue)
            detail_sp = (await http.get(f"/exams/{sp_ex['id']}")).raise_for_status().json()
            assert detail_sp["status"] == "EXPIRED"
            monkeypatch.undo()
            async with factory() as sp_check:
                sp_row = await sp_check.get(Exam, sp_ex["id"])
                assert sp_row.status == Exam.STATUS_EXPIRED
                assert sp_row.submitted_at is None

            # 3. P1-#1: ABORTED exam retaining active_scoring_run_id returns None from expire_or_auto_submit
            aborted_ex = await _create_exam(http, [qs[0].id], duration_minutes=10)
            (await http.post(
                f"/exams/{aborted_ex['id']}/answers",
                json={"order_no": 1, "structured_answer": {"choice_indices": [0, 2]}, "expected_revision": 0},
            )).raise_for_status()
            (await http.post(f"/exams/{aborted_ex['id']}/submit", json={"answers": []})).raise_for_status()
            await db_session.execute(
                update(Exam).where(Exam.id == aborted_ex["id"]).values(status="ABORTED")
            )
            await db_session.commit()
            async with factory() as check_s:
                ws_obj = await check_s.get(Workspace, test_workspace.id)
                ex_obj = await check_s.get(Exam, aborted_ex["id"])
                assert ex_obj.active_scoring_run_id is not None
                assert await exp_mod.expire_or_auto_submit(check_s, ws_obj, ex_obj) is None

            # 4. P1-#2: poison item raising unexpected RuntimeError in sweep does not crash worker or block sibling exam
            poison_ex = await _create_exam(http, [qs[0].id], duration_minutes=10)
            healthy_ex = await _create_exam(http, [qs[0].id], duration_minutes=10)
            (await http.post(
                f"/exams/{healthy_ex['id']}/answers",
                json={"order_no": 1, "structured_answer": {"choice_indices": [0, 2]}, "expected_revision": 0},
            )).raise_for_status()
            past = datetime.now(timezone.utc) - timedelta(minutes=25)
            await db_session.execute(
                update(Exam).where(Exam.id.in_([poison_ex["id"], healthy_ex["id"]])).values(started_at=past)
            )
            await db_session.commit()

            orig_fn = exp_mod.expire_or_auto_submit

            async def _boom_on_poison(sess, ws_arg, exam_arg, **kw):
                if exam_arg.id == poison_ex["id"]:
                    raise RuntimeError("simulated corrupt jsonb poison row")
                return await orig_fn(sess, ws_arg, exam_arg, **kw)

            monkeypatch.setattr(exp_mod, "expire_or_auto_submit", _boom_on_poison)
            processed = await exp_mod.sweep_expired_exams(factory)
            assert processed >= 1
            async with factory() as verify_s:
                healthy_row = await verify_s.get(Exam, healthy_ex["id"])
                assert healthy_row.status == Exam.STATUS_SCORING
                assert healthy_row.active_scoring_run_id is not None
                run_obj = await verify_s.get(ScoringRun, healthy_row.active_scoring_run_id)
                assert run_obj is not None
    finally:
        await db_session.rollback()
        await db_session.execute(delete(LearningTask).where(LearningTask.workspace_id == test_workspace.id))
        await db_session.execute(delete(Evidence).where(Evidence.workspace_id == test_workspace.id))
        await db_session.execute(delete(SkillState).where(SkillState.workspace_id == test_workspace.id))
        await db_session.execute(text("DELETE FROM workspace_skills WHERE skill_id = :sid"), {"sid": skill.id})
        await db_session.execute(delete(Exam).where(Exam.workspace_id == test_workspace.id))
        await db_session.execute(delete(Question).where(Question.id.in_([q.id for q in qs])))
        await db_session.execute(delete(Skill).where(Skill.id == skill.id))
        await db_session.commit()
